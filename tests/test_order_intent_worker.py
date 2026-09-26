"""OrderIntent + recoverable worker: persist on kline, REST off-stack.

Mock exchange only. No network.
"""
from __future__ import annotations

import asyncio
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from engine.live.exec_submit import (
    GOLDEN_ENA_LONG,
    GOLDEN_OP_LONG,
    GOLDEN_TIA_SHORT,
    mark_submit_attempt,
    persist_intent_before_network,
    stable_open_client_order_id,
)
from engine.live.order_intent import (
    OrderIntentStore,
    get_store,
    reset_store,
    snapshot_trade_event,
)
from engine.live.order_worker import (
    OrderWorker,
    configure_worker,
    enqueue_open_intent,
    reset_worker,
)
from engine.live import position_caps as caps
from engine.trader import EventType, Side, TradeEvent
from exchange.binance_client import BinanceClient, OrderResult


def _sid_tia():
    return GOLDEN_TIA_SHORT


def _sid_ena():
    return GOLDEN_ENA_LONG


def _evt(sid: str, side: str, symbol: str) -> TradeEvent:
    ev = EventType.OPEN_SHORT if side == "SHORT" else EventType.OPEN_LONG
    return TradeEvent(
        event=ev,
        coin=symbol.replace("USDT", ""),
        timestamp="1787601600000",
        bar_index=1,
        side=Side.SHORT if side == "SHORT" else Side.LONG,
        entry_price=1.0,
        entry_price_raw=1.0,
        stop_loss=1.1 if side == "SHORT" else 0.9,
        risk_distance=0.1,
        omega=2.5,
        engine_source="MR",
        entry_mode="MR_EDGE",
        position_risk_pct=0.05,
    )


class _Persist:
    def __init__(self):
        self.events = []

    def __call__(self, **kwargs):
        self.events.append(dict(kwargs))

    def names(self):
        return [e.get("event") for e in self.events]


class MockExchange:
    def __init__(self, mode: str = "ack"):
        self.mode = mode
        self.place_calls = []
        self.network = []
        self.orders = {}
        self.positions = {}
        self.clock_skew_blocks_open = False
        self._time_offset_ms = 0

    def clock_skew_blocks_new_opens(self):
        return bool(self.clock_skew_blocks_open)

    async def maybe_resync_time(self, *, min_interval_s: float = 300.0):
        return False

    async def get_usdt_balance(self):
        self.network.append("get_usdt_balance")
        if self.mode == "balance_sleep30":
            await asyncio.sleep(30)
            return 10000.0
        if self.mode == "balance_timeout":
            raise TimeoutError("get_usdt_balance")
        if self.mode == "balance0":
            return 0.0
        return 10000.0

    async def set_leverage(self, symbol, leverage):
        self.network.append("set_leverage")
        return {"leverage": leverage}

    async def place_market_order(self, symbol, side, quantity, position_side="BOTH", client_order_id=""):
        self.network.append("place_market_order")
        self.place_calls.append(str(client_order_id))
        if self.mode == "ack":
            self.orders[client_order_id] = True
            self.positions[symbol] = {"positionAmt": quantity if side == "BUY" else -quantity}
            return OrderResult(
                order_id=11,
                symbol=symbol,
                side=side,
                status="FILLED",
                avg_price=1.0,
                quantity=quantity,
                executed_qty=quantity,
                client_order_id=client_order_id,
            )
        raise AssertionError(f"place should not run in mode={self.mode}")

    async def lookup_filled_order_by_client_id(self, symbol, client_order_id, *, limit=80):
        self.network.append("lookup")
        if self.mode == "reconcile_empty":
            return None
        if client_order_id in self.orders:
            return OrderResult(
                order_id=11,
                symbol=symbol,
                status="FILLED",
                avg_price=1.0,
                quantity=1.0,
                executed_qty=1.0,
                client_order_id=client_order_id,
            )
        return None

    async def get_position(self, symbol):
        return self.positions.get(symbol) or {"positionAmt": 0}


class FakeAgent:
    def __init__(self, symbol: str, exch: MockExchange, persist: _Persist, trader=None):
        self.symbol = symbol
        self.client = exch
        self.dry_run = False
        self.state = SimpleNamespace(position_open=False, entry_price=0.0, entry_omega=0.0, last_price=1.0)
        self.trader = trader or SimpleNamespace(
            _pending_signal_id="",
            _cur_omega=2.5,
            has_position=False,
            abort_open=lambda: None,
            confirm_open_filled=lambda **k: None,
            set_actual_leverage=lambda x: None,
            seed_trend_position=lambda **k: None,
        )
        self._persist = persist
        self._open_intent_persisted = False
        self._open_intent_coid = ""
        self._last_open_client_order_id = ""
        self._last_closed_kline_start_ms = 1787601600000
        self.leverage = 5
        self._logger = SimpleNamespace(
            info=lambda *a, **k: None,
            warning=lambda *a, **k: None,
            error=lambda *a, **k: None,
        )

    def _record_execution_event(self, **kwargs):
        self._persist(**kwargs)

    def _persist_fn(self, *, evt_side="", coid=""):
        def _p(**kwargs):
            self._record_execution_event(**kwargs)
        return _p

    def _persist_open_intent(self, evt, *, evt_side: str) -> str:
        from engine.live.exec_submit import persist_intent_before_network, stable_open_client_order_id
        from engine.live.order_intent import get_store, snapshot_trade_event
        sid = str(getattr(self.trader, "_pending_signal_id", "") or "").strip() or str(evt.event)
        coid = stable_open_client_order_id(sid)
        persist_intent_before_network(
            self._persist_fn(evt_side=evt_side, coid=coid),
            signal_id=sid,
            side=evt_side,
            symbol=self.symbol,
            client_order_id=coid,
        )
        store = get_store()
        store.create(
            signal_id=sid,
            client_order_id=coid,
            symbol=self.symbol,
            side=evt_side,
            quantity=0.0,
            origin_engine="MR",
            entry_mode="MR_EDGE",
            permission_snapshot_version="test",
            evt_snapshot=snapshot_trade_event(evt, evt_side=evt_side),
            emit_event=False,
        )
        self._open_intent_persisted = True
        self._open_intent_coid = coid
        self._last_open_client_order_id = coid
        return coid

    def _mark_submit_attempt(self, *, evt_side, coid, signal_id=""):
        mark_submit_attempt(self._persist_fn(evt_side=evt_side, coid=coid), signal_id=signal_id, side=evt_side, symbol=self.symbol, client_order_id=coid)
        get_store().mark_submit_attempt(client_order_id=coid, emit_event=False)
        return coid

    async def _handle_open_after_permit(self, evt, *, evt_side: str, symbol_upper: str) -> None:
        if self.client.mode in {"balance_timeout", "balance_sleep30"}:
            try:
                await self.client.get_usdt_balance()
            except Exception as e:
                self.state.position_open = False
                self.trader.abort_open()
                raise
        if self.client.mode == "try_open_fail":
            self.state.position_open = False
            self.trader.abort_open()
            return
        coid = str(self._open_intent_coid or "")
        if not coid:
            coid = self._persist_open_intent(evt, evt_side=evt_side)
        self._mark_submit_attempt(evt_side=evt_side, coid=coid)
        order = await self.client.place_market_order(self.symbol, "SELL" if evt_side == "SHORT" else "BUY", 1.0, client_order_id=coid)
        if getattr(order, "error", None):
            self.state.position_open = False
            self.trader.abort_open()
            return
        self.state.position_open = True
        self._record_execution_event(stage="order", event="ORDER_SUBMIT_ACK", side=evt_side, client_order_id=coid)

    async def sync_position_from_exchange(self):
        pos = await self.client.get_position(self.symbol)
        amt = float((pos or {}).get("positionAmt", 0) or 0)
        self.state.position_open = abs(amt) > 1e-12


@pytest.fixture
def store(tmp_path):
    from engine.live import protection_slots

    reset_store()
    reset_worker()
    caps._RESERVATIONS.clear()
    protection_slots.reset_for_tests()
    protection_slots.mark_exchange_algo_count(0)
    st = get_store(tmp_path)
    yield st
    reset_store()
    reset_worker()
    caps._RESERVATIONS.clear()
    protection_slots.reset_for_tests()


def _create(store: OrderIntentStore, persist: _Persist, sid: str, side: str, symbol: str, **kw):
    coid = stable_open_client_order_id(sid)
    persist_intent_before_network(persist, signal_id=sid, side=side, symbol=symbol, client_order_id=coid)
    it = store.create(
        signal_id=sid,
        client_order_id=coid,
        symbol=symbol,
        side=side,
        quantity=0.0,
        origin_engine="MR",
        entry_mode="MR_EDGE",
        permission_snapshot_version="test",
        evt_snapshot=snapshot_trade_event(_evt(sid, side, symbol), evt_side=side),
        emit_event=False,
        **kw,
    )
    return it


def test_intent_created_only_from_persist_helper():
    persist = _Persist()
    coid = persist_intent_before_network(persist, signal_id=_sid_tia(), side="SHORT", symbol="TIAUSDT")
    assert persist.names() == ["INTENT_CREATED"]
    mark_submit_attempt(persist, signal_id=_sid_tia(), side="SHORT", symbol="TIAUSDT", client_order_id=coid)
    assert persist.names() == ["INTENT_CREATED", "ORDER_SUBMIT_ATTEMPT"]


def test_same_signal_id_one_valid_intent(store):
    persist = _Persist()
    a = _create(store, persist, _sid_tia(), "SHORT", "TIAUSDT")
    b = _create(store, persist, _sid_tia(), "SHORT", "TIAUSDT")
    assert a.intent_id == b.intent_id
    valids = [x for x in store.all() if x.is_valid() and x.signal_id == _sid_tia()]
    assert len(valids) == 1


def test_recycle_unsubmitted_failed_intent_same_coid(store):
    persist = _Persist()
    first = _create(store, persist, _sid_tia(), "SHORT", "TIAUSDT")
    store.mark_status(first.intent_id, "FAILED", order_state="FAILED")
    assert store.get(first.intent_id).is_valid() is False
    again = _create(store, persist, _sid_tia(), "SHORT", "TIAUSDT")
    assert again.intent_id == first.intent_id
    assert again.client_order_id == first.client_order_id
    assert again.status == "PENDING"
    assert again.order_state == "NONE"
    assert again.submit_attempted() is False
    valids = [x for x in store.all() if x.is_valid() and x.signal_id == _sid_tia()]
    assert len(valids) == 1


def test_recycle_does_not_reuse_submitted_failed_intent(store):
    persist = _Persist()
    first = _create(store, persist, _sid_ena(), "LONG", "ENAUSDT")
    store.mark_submit_attempt(first.intent_id, emit_event=False)
    store.mark_status(first.intent_id, "FAILED", order_state="FAILED")
    again = _create(store, persist, _sid_ena(), "LONG", "ENAUSDT")
    assert again.intent_id == first.intent_id
    assert again.status == "FAILED"
    assert again.submit_attempted() is True


@pytest.mark.asyncio
async def test_persist_enqueue_returns_under_1s_despite_slow_balance(store):
    persist = _Persist()
    exch = MockExchange("balance_sleep30")
    agent = FakeAgent("TIAUSDT", exch, persist)
    agent.trader._pending_signal_id = _sid_tia()
    evt = _evt(_sid_tia(), "SHORT", "TIAUSDT")
    worker = configure_worker(store, agents={"TIAUSDT": agent}, client=exch)
    caps.reserve_open_slot("TIAUSDT", "SHORT")

    async def handle_open_wrapper():
        persist(stage="permission", event="PERMISSION_GRANTED", reason="OK", side="SHORT")
        coid = agent._persist_open_intent(evt, evt_side="SHORT")
        it = store.get_by_coid(coid)
        enqueue_open_intent(it, agent=agent)
        return it

    t0 = time.perf_counter()
    it = await asyncio.wait_for(handle_open_wrapper(), timeout=25)
    elapsed = time.perf_counter() - t0
    assert elapsed < 1.0
    assert it is not None
    assert it.status == "PENDING"
    assert "INTENT_CREATED" in persist.names()
    assert "TIAUSDT" in caps._RESERVATIONS


@pytest.mark.asyncio
async def test_wait_for_cancel_does_not_abort_persisted_intent(store):
    persist = _Persist()
    exch = MockExchange("ack")
    agent = FakeAgent("TIAUSDT", exch, persist)
    agent.trader._pending_signal_id = _sid_tia()
    evt = _evt(_sid_tia(), "SHORT", "TIAUSDT")
    configure_worker(store, agents={"TIAUSDT": agent}, client=exch)
    caps.reserve_open_slot("TIAUSDT", "SHORT")

    async def post_permit_then_hang():
        persist(stage="permission", event="PERMISSION_GRANTED", reason="OK", side="SHORT")
        coid = agent._persist_open_intent(evt, evt_side="SHORT")
        it = store.get_by_coid(coid)
        enqueue_open_intent(it, agent=agent)
        try:
            await asyncio.sleep(30)
        except asyncio.CancelledError:
            if agent._open_intent_persisted:
                persist(stage="order", event="CANCELLED_ON_KLINE_AFTER_INTENT", reason="wrapper")
                return it
            raise

    # wait_for cancels the hang; wrapper swallows CancelledError after persist
    # and must not abort/release the Intent (same as on_kline after persist).
    it = await asyncio.wait_for(post_permit_then_hang(), timeout=0.2)
    assert it is not None
    assert it.status == "PENDING"
    assert "TIAUSDT" in caps._RESERVATIONS
    assert "CANCELLED_ON_KLINE_AFTER_INTENT" in persist.names()
    assert it.status not in {"CANCELLED", "FAILED"}
    assert store.get(it.intent_id).status == "PENDING"


def test_intent_created_within_1s_of_permission(store):
    persist = _Persist()
    t0 = time.perf_counter()
    persist(stage="permission", event="PERMISSION_GRANTED", reason="OK", side="SHORT")
    _create(store, persist, _sid_tia(), "SHORT", "TIAUSDT")
    elapsed = time.perf_counter() - t0
    assert elapsed < 1.0
    names = persist.names()
    assert names.index("PERMISSION_GRANTED") < names.index("INTENT_CREATED")
    assert "ORDER_SUBMIT_ATTEMPT" not in names


def test_cancel_before_submit_releases(store):
    persist = _Persist()
    store.set_persist(persist)
    it = _create(store, persist, _sid_tia(), "SHORT", "TIAUSDT")
    caps.reserve_open_slot("TIAUSDT", "SHORT")
    agent = FakeAgent("TIAUSDT", MockExchange("ack"), persist)
    worker = OrderWorker(store, agents={"TIAUSDT": agent})
    out = worker.cancel_before_submit(it.intent_id, agent)
    assert out is not None
    assert out.status == "CANCELLED"
    assert out.order_state == "CANCELLED"
    assert "TIAUSDT" not in caps._RESERVATIONS
    assert "CANCELLED" in persist.names()


@pytest.mark.asyncio
async def test_timeout_after_submit_unknown_then_reconcile(store):
    persist = _Persist()
    store.set_persist(persist)
    it = _create(store, persist, _sid_ena(), "LONG", "ENAUSDT")
    caps.reserve_open_slot("ENAUSDT", "LONG")
    store.mark_submit_attempt(it.intent_id)
    assert "ENAUSDT" in caps._RESERVATIONS
    exch = MockExchange("ack")
    exch.orders[it.client_order_id] = True
    exch.positions["ENAUSDT"] = {"positionAmt": 1.0}
    agent = FakeAgent("ENAUSDT", exch, persist)
    worker = OrderWorker(store, agents={"ENAUSDT": agent}, client=exch)
    latest = store.get(it.intent_id)
    assert latest.submit_attempted()
    out = worker.cancel_before_submit(it.intent_id, agent)
    assert out.status == "UNKNOWN"
    assert "ENAUSDT" in caps._RESERVATIONS
    rec = await worker.reconcile(store.get(it.intent_id), agent)
    assert rec.status == "ACK"
    assert "ORDER_FOUND" in persist.names() or rec.status == "ACK"


@pytest.mark.asyncio
async def test_timeout_after_submit_not_found_releases(store):
    persist = _Persist()
    store.set_persist(persist)
    it = _create(store, persist, _sid_ena(), "LONG", "ENAUSDT")
    caps.reserve_open_slot("ENAUSDT", "LONG")
    store.mark_submit_attempt(it.intent_id)
    exch = MockExchange("reconcile_empty")
    agent = FakeAgent("ENAUSDT", exch, persist)
    worker = OrderWorker(store, agents={"ENAUSDT": agent}, client=exch)
    rec = await worker.reconcile(store.get(it.intent_id), agent)
    assert rec.status == "FAILED"
    assert "ORDER_NOT_FOUND" in persist.names()
    assert "ENAUSDT" not in caps._RESERVATIONS


@pytest.mark.asyncio
async def test_timeout_after_submit_all_queries_fail_stays_unknown(store):
    class AllQueriesTimeoutExchange(MockExchange):
        async def lookup_filled_order_by_client_id(self, symbol, client_order_id, *, limit=80):
            raise TimeoutError("lookup")

        async def get_all_orders(self, symbol, limit=80):
            raise TimeoutError("get_all_orders")

        async def get_position(self, symbol):
            raise TimeoutError("get_position")

    persist = _Persist()
    store.set_persist(persist)
    it = _create(store, persist, _sid_ena(), "LONG", "ENAUSDT")
    caps.reserve_open_slot("ENAUSDT", "LONG")
    store.mark_submit_attempt(it.intent_id)
    exch = AllQueriesTimeoutExchange()
    agent = FakeAgent("ENAUSDT", exch, persist)
    worker = OrderWorker(store, agents={"ENAUSDT": agent}, client=exch)

    rec = await worker.reconcile(store.get(it.intent_id), agent)

    assert rec.status == "UNKNOWN"
    assert rec.order_state == "UNKNOWN"
    assert rec.reservation_owned is True
    assert "RECONCILE_DEFERRED" in persist.names()
    assert "ORDER_NOT_FOUND" not in persist.names()
    assert "ENAUSDT" in caps._RESERVATIONS


def test_trend_final_gate_exception_fails_closed(store, monkeypatch, tmp_path):
    from engine.live import exec_safety
    from engine.orthogonal import directional_guard

    persist = _Persist()
    it = _create(store, persist, _sid_ena(), "LONG", "ENAUSDT")
    snap = dict(it.evt_snapshot)
    snap["live_executable"] = True
    it = store.update(it.intent_id, origin_engine="TREND", evt_snapshot=snap)
    exch = MockExchange()
    agent = FakeAgent("ENAUSDT", exch, persist)
    agent.state_writer = SimpleNamespace(
        _dir=tmp_path,
        _state=SimpleNamespace(balance=SimpleNamespace(total_balance=10000.0)),
    )
    monkeypatch.setattr(exec_safety, "kill_switch_blocks_intent", lambda *args, **kwargs: (False, ""))
    monkeypatch.setattr(exec_safety, "event_mode_blocks_opens", lambda *args, **kwargs: (False, ""))
    monkeypatch.setattr(directional_guard, "check_open", lambda **kwargs: (_ for _ in ()).throw(RuntimeError("gate")))
    monkeypatch.setenv("V5_TREND_SHADOW", "0")
    monkeypatch.setenv("V5_FAST_TREND_ENTRY_ENABLE", "1")
    monkeypatch.setenv("V5_REGIME_ROUTER_TREND_OPENS", "1")
    worker = OrderWorker(store, agents={"ENAUSDT": agent}, client=exch)

    allowed, reason = worker._should_enqueue(it)

    assert allowed is False
    assert reason == "FINAL_GATE_FAILED:RuntimeError"


@pytest.mark.asyncio
async def test_restart_mid_submitting_reconcile_only(store, tmp_path):
    persist = _Persist()
    store.set_persist(persist)
    it = _create(store, persist, _sid_tia(), "SHORT", "TIAUSDT")
    store.mark_submit_attempt(it.intent_id)
    exch = MockExchange("ack")
    exch.orders[it.client_order_id] = True
    exch.positions["TIAUSDT"] = {"positionAmt": -1.0}
    agent = FakeAgent("TIAUSDT", exch, persist)
    agent._open_intent_coid = it.client_order_id
    # New worker, load disk, must not place again
    reset_worker()
    store2 = OrderIntentStore(tmp_path, persist=persist)
    loaded = store2.get_by_signal(_sid_tia())
    assert loaded is not None
    assert loaded.submit_attempted()
    worker = OrderWorker(store2, agents={"TIAUSDT": agent}, client=exch)
    await worker.resume_from_disk()
    await worker.process_intent(loaded.intent_id)
    assert exch.place_calls == []
    latest = store2.get(loaded.intent_id)
    assert latest.status == "ACK"
    assert latest.order_state == "ACK"


@pytest.mark.asyncio
async def test_same_client_order_id_one_place(store):
    persist = _Persist()
    it = _create(store, persist, _sid_tia(), "SHORT", "TIAUSDT")
    exch = MockExchange("ack")
    agent = FakeAgent("TIAUSDT", exch, persist)
    agent.trader._pending_signal_id = _sid_tia()
    agent._open_intent_coid = it.client_order_id
    worker = OrderWorker(store, agents={"TIAUSDT": agent}, client=exch)
    await worker.process_intent(it.intent_id)
    # duplicate enqueue of same signal
    it2 = store.create(
        signal_id=_sid_tia(),
        client_order_id=it.client_order_id,
        symbol="TIAUSDT",
        side="SHORT",
        origin_engine="MR",
        entry_mode="MR_EDGE",
        permission_snapshot_version="test",
        emit_event=False,
    )
    assert it2.intent_id == it.intent_id
    if not it2.is_terminal():
        await worker.process_intent(it2.intent_id)
    assert exch.place_calls.count(it.client_order_id) == 1


@pytest.mark.asyncio
async def test_stale_position_open_without_submit_is_not_ack(store):
    persist = _Persist()
    it = _create(store, persist, _sid_tia(), "SHORT", "TIAUSDT")
    exch = MockExchange("try_open_fail")
    agent = FakeAgent("TIAUSDT", exch, persist)
    agent.state.position_open = True
    worker = OrderWorker(store, agents={"TIAUSDT": agent}, client=exch)
    out = await worker.process_intent(it.intent_id)
    assert out.status == "FAILED"
    assert out.order_state == "FAILED"
    assert "place_market_order" not in exch.network
    assert store.get(it.intent_id).submit_attempted() is False


@pytest.mark.asyncio
async def test_try_open_fail_is_fail_not_opened(store):
    persist = _Persist()
    it = _create(store, persist, _sid_tia(), "SHORT", "TIAUSDT")
    exch = MockExchange("try_open_fail")
    aborted = {"n": 0}

    def _abort():
        aborted["n"] += 1

    agent = FakeAgent("TIAUSDT", exch, persist, trader=SimpleNamespace(
        _pending_signal_id=_sid_tia(),
        _cur_omega=2.5,
        has_position=False,
        abort_open=_abort,
        confirm_open_filled=lambda **k: None,
        set_actual_leverage=lambda x: None,
        seed_trend_position=lambda **k: None,
    ))
    caps.reserve_open_slot("TIAUSDT", "SHORT")
    worker = OrderWorker(store, agents={"TIAUSDT": agent}, client=exch)
    out = await worker.process_intent(it.intent_id)
    assert out.status == "FAILED"
    assert agent.state.position_open is False
    assert aborted["n"] >= 1
    assert "place_market_order" not in exch.network


@pytest.mark.asyncio
async def test_fail_closed_releases_confirm_queue(store, tmp_path):
    from engine.live import confirm_queue as cq

    persist = _Persist()
    cq.configure(tmp_path)
    sid = _sid_tia()
    cq.upsert_item(
        {
            "signal_id": sid,
            "symbol": "TIAUSDT",
            "side": "SHORT",
            "origin_engine": "MR",
            "created_at": time.time() - 30,
            "created_bar_ts": 1,
            "required_confirm_bars": 1,
            "confirmed_bars": 1,
            "expires_at": time.time() + 600,
            "status": "INTENT_CREATED",
            "client_order_id": stable_open_client_order_id(sid),
        },
        tmp_path,
    )
    it = _create(store, persist, sid, "SHORT", "TIAUSDT")
    worker = OrderWorker(store, agents={})
    out = worker.fail_closed(it, None, reason="BALANCE_UNKNOWN:TimeoutError")
    assert out.status == "FAILED"
    loaded = [x for x in cq.load_items(tmp_path) if x["signal_id"] == sid][0]
    assert loaded["status"] == "CONFIRMED"


@pytest.mark.asyncio
async def test_account_timeout_balance_unknown_not_empty(store):
    persist = _Persist()
    it = _create(store, persist, _sid_ena(), "LONG", "ENAUSDT")
    exch = MockExchange("balance_timeout")
    agent = FakeAgent("ENAUSDT", exch, persist)
    agent.trader._pending_signal_id = _sid_ena()
    caps.mark_positions_unknown("test_timeout")
    sw = SimpleNamespace(_state=SimpleNamespace(exchange_positions={}, agents={}))
    sw._live_agents = {}
    assert caps.positions_book_unknown(sw) is True
    worker = OrderWorker(store, agents={"ENAUSDT": agent}, client=exch)
    out = await worker.process_intent(it.intent_id)
    assert out.status == "FAILED"
    assert agent.state.position_open is False
    assert "place_market_order" not in exch.network
    assert caps.positions_book_unknown(sw) is True
    caps.mark_positions_authoritative(sw)


@pytest.mark.asyncio
async def test_tia_ena_op_permit_replay_end_to_end(store):
    """Replay the three historical permit cases through persist → worker → ACK/CANCEL."""
    persist = _Persist()
    store.set_persist(persist)
    cases = (
        (GOLDEN_TIA_SHORT, "SHORT", "TIAUSDT", "ack"),
        (GOLDEN_ENA_LONG, "LONG", "ENAUSDT", "ack"),
        (GOLDEN_OP_LONG, "LONG", "OPUSDT", "cancel_before_submit"),
    )
    for sid, side, symbol, path in cases:
        persist(stage="permission", event="PERMISSION_GRANTED", reason="OK", side=side)
        it = _create(store, persist, sid, side, symbol)
        caps.reserve_open_slot(symbol, side)
        names = persist.names()
        assert names.index("PERMISSION_GRANTED") < names.index("INTENT_CREATED")
        assert it.signal_id == sid
        assert it.client_order_id == stable_open_client_order_id(sid)
        assert it.status == "PENDING"
        if path == "cancel_before_submit":
            worker = OrderWorker(store)
            out = worker.cancel_before_submit(it.intent_id)
            assert out.status == "CANCELLED"
            assert symbol not in caps._RESERVATIONS
            continue
        exch = MockExchange("ack")
        agent = FakeAgent(symbol, exch, persist)
        agent.trader._pending_signal_id = sid
        agent._open_intent_coid = it.client_order_id
        worker = OrderWorker(store, agents={symbol: agent}, client=exch)
        out = await worker.process_intent(it.intent_id)
        assert out.status == "ACK"
        assert agent.state.position_open is True
        assert exch.place_calls == [it.client_order_id]


def test_op_1224_class_permission_then_cancel_explicit(store):
    persist = _Persist()
    store.set_persist(persist)
    persist(stage="permission", event="PERMISSION_GRANTED", reason="OK", side="LONG")
    it = _create(store, persist, "OPUSDT|MR|1|LONG|mr-4h-edge-v5", "LONG", "OPUSDT")
    caps.reserve_open_slot("OPUSDT", "LONG")
    assert it.submit_attempted() is False
    worker = OrderWorker(store)
    out = worker.cancel_before_submit(it.intent_id)
    assert out.status == "CANCELLED"
    assert "CANCELLED" in persist.names()
    assert "ORDER_SUBMIT_ATTEMPT" not in persist.names()
    assert "OPUSDT" not in caps._RESERVATIONS


@pytest.mark.asyncio
async def test_golden_tia_ena_ack_or_not_found(store):
    persist = _Persist()
    for sid, side, symbol in ((_sid_tia(), "SHORT", "TIAUSDT"), (_sid_ena(), "LONG", "ENAUSDT")):
        it = _create(store, persist, sid, side, symbol)
        exch = MockExchange("ack")
        agent = FakeAgent(symbol, exch, persist)
        agent.trader._pending_signal_id = sid
        agent._open_intent_coid = it.client_order_id
        worker = OrderWorker(store, agents={symbol: agent}, client=exch)
        out = await worker.process_intent(it.intent_id)
        assert out.status == "ACK"
        assert agent.state.position_open is True
        assert exch.place_calls == [it.client_order_id]

    # NOT_FOUND path
    sid = _sid_tia() + "|ghost"
    it = _create(store, persist, sid, "SHORT", "TIAUSDT")
    store.mark_submit_attempt(it.intent_id)
    exch = MockExchange("reconcile_empty")
    agent = FakeAgent("TIAUSDT", exch, persist)
    worker = OrderWorker(store, agents={"TIAUSDT": agent}, client=exch)
    rec = await worker.reconcile(store.get(it.intent_id), agent)
    assert rec.status == "FAILED"
    assert "ORDER_NOT_FOUND" in persist.names()


def test_clock_offset_is_compensated_not_blocked():
    from exchange.binance_client import compensated_offset_ms

    off, rtt = compensated_offset_ms(t0_ms=1000.0, t1_ms=1080.0, server_ms=4080.0)
    assert rtt == 80.0
    assert abs(off - 3040) <= 1
    BinanceClient._clock_skew_blocks_open = False
    BinanceClient._shared_time_sync_ok = True
    BinanceClient._shared_time_sync_monotonic = time.monotonic()
    c = BinanceClient(api_key="x", api_secret="y")
    c._time_offset_ms = 3610
    c._last_rtt_ms = 80.0
    c._time_sync_ok = True
    c._apply_clock_skew_gate()
    assert c.clock_skew_blocks_new_opens() is False
    BinanceClient._clock_skew_blocks_open = False
    BinanceClient._shared_time_sync_ok = False


def test_missing_time_sync_blocks_open():
    BinanceClient._clock_skew_blocks_open = False
    BinanceClient._shared_time_sync_ok = False
    BinanceClient._shared_time_sync_monotonic = 0.0
    c = BinanceClient(api_key="x", api_secret="y")
    c._time_sync_ok = False
    c._apply_clock_skew_gate()
    assert c.clock_skew_blocks_new_opens() is True
    assert c._clock_skew_reason == "TIME_SYNC_MISSING"
    BinanceClient._clock_skew_blocks_open = False


@pytest.mark.asyncio
async def test_failed_resync_keeps_last_good_offset():
    BinanceClient._clock_skew_blocks_open = False
    BinanceClient._shared_time_sync_ok = True
    BinanceClient._shared_time_sync_monotonic = time.monotonic()
    BinanceClient._shared_time_offset_ms = 216
    BinanceClient._shared_last_rtt_ms = 80.0
    c = BinanceClient(api_key="x", api_secret="y")
    c._time_sync_ok = True
    c._time_offset_ms = 216
    c._last_rtt_ms = 80.0

    class _FailCM:
        async def __aenter__(self):
            raise TimeoutError("handshake")

        async def __aexit__(self, *a):
            return False

    class _Sess:
        def get(self, url):
            return _FailCM()

    c._session = _Sess()
    with pytest.raises(Exception):
        await c.sync_time()
    assert c._time_sync_ok is True
    c._apply_clock_skew_gate()
    assert c.clock_skew_blocks_new_opens() is False
    BinanceClient._clock_skew_blocks_open = False
    BinanceClient._shared_time_sync_ok = False


def test_protection_pool_routing():
    c = BinanceClient(api_key="x", api_secret="y")
    assert c._pool_for("/fapi/v1/order") == "order"
    assert c._pool_for("/fapi/v1/algoOrder") == "protection"
    assert c._pool_for("/fapi/v1/batchOrders") == "protection"
    assert c._pool_for("/fapi/v1/klines") == "kline"
    assert c._pool_for("/fapi/v2/balance") == "account"
    assert c._pool_for("/fapi/v1/userTrades") == "account"
    assert c._pool_for("/fapi/v1/order", pool="protection") == "protection"


def test_symbol_has_inflight_open(tmp_path: Path):
    from engine.live.order_intent import OrderIntent, symbol_has_inflight_open

    reset_store()
    store = get_store(state_dir=tmp_path)
    now = time.time()
    it = OrderIntent(
        intent_id="OItest1",
        signal_id="LTCUSDT|MR|1|LONG|x",
        client_order_id="V5Otest1",
        symbol="LTCUSDT",
        side="LONG",
        quantity=1.0,
        origin_engine="MR",
        entry_mode="MR_EDGE",
        permission_snapshot_version="v",
        created_at=now,
        expires_at=now + 600,
        status="PENDING",
    )
    store._items[it.intent_id] = it
    store._save_unlocked()
    assert symbol_has_inflight_open("LTCUSDT", now=now, state_dir=tmp_path) is True
    store.update(it.intent_id, status="ACK", order_state="ACK")
    assert symbol_has_inflight_open("LTCUSDT", now=now, state_dir=tmp_path) is False
    reset_store()
