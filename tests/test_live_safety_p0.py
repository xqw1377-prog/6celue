"""P0 live-safety: instance lock, confirm-queue ownership, protection truth, sizing gate."""
from __future__ import annotations

import os
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from engine.live import confirm_queue as cq
from engine.live import instance_lock as ilock
from engine.live import protection_truth as pt
from engine.live.sizing_gate import (
    TREND_ALLOCATOR,
    TREND_CONTINUATION_TOPOLOGY,
    resolve_open_sizing,
    trend_explicit_authorized,
)
from engine.trader import Bar, EventType, OpenPosition, Side, TradeEvent, V4LiveTrader


def _evt(**kw):
    base = dict(
        event=EventType.OPEN_LONG,
        coin="ETH",
        timestamp="1",
        bar_index=1,
        side=Side.LONG,
        entry_price=100.0,
        stop_loss=99.0,
        engine_source="MR",
    )
    base.update(kw)
    return TradeEvent(**base)


def test_manual_custody_ignores_strategy_exit_stack():
    trader = V4LiveTrader.__new__(V4LiveTrader)
    trader.audit_source = "live"
    trader._bar_idx = 100
    trader._position = OpenPosition(
        side=Side.LONG,
        entry_bar=1,
        entry_price=100.0,
        entry_price_raw=100.0,
        stop_loss=90.0,
        risk_distance=10.0,
        confirmed=True,
        manual_custody=True,
        origin_engine="MANUAL_CUSTODY",
    )
    events = trader._manage_position(
        Bar(timestamp="1", open=100.0, high=110.0, low=95.0, close=96.0, volume=1.0)
    )
    assert events == []
    assert trader._position is not None


def test_manual_custody_disables_hermes_market_exits():
    trader = V4LiveTrader.__new__(V4LiveTrader)
    trader._position = OpenPosition(
        side=Side.LONG,
        entry_bar=1,
        entry_price=100.0,
        entry_price_raw=100.0,
        stop_loss=90.0,
        risk_distance=10.0,
        confirmed=True,
        manual_custody=True,
    )
    assert trader.maybe_hermes_stoploss_audit_by_mark(mark_price=95.0) == []
    assert trader.maybe_hermes_takeprofit_audit_by_mark(mark_price=105.0) == []


def test_heartbeat_recovers_stop_before_unprotected_flatten():
    import inspect

    from engine.live.heartbeat import v5_heartbeat_loop

    src = inspect.getsource(v5_heartbeat_loop)
    recover = src.index("UNPROTECTED recovered with stop before flatten")
    flatten = src.index("UNPROTECTED flatten coid=")
    assert recover < flatten


def _emergency_close_agent(client):
    from engine.live.agent import V5TradingAgent

    agent = V5TradingAgent.__new__(V5TradingAgent)
    events = []
    flattened = []
    agent.symbol = "ETHUSDT"
    agent.client = client
    agent.state_writer = None
    agent.state = SimpleNamespace(position_open=True)
    agent.trader = SimpleNamespace(
        force_flatten=lambda: flattened.append("force"),
        confirm_flatten_complete=lambda: flattened.append("confirm"),
    )
    agent._last_open_client_order_id = "V5Oopen"
    agent._make_client_order_id = lambda kind: "V5Cclose"
    agent._record_execution_event = lambda **kwargs: events.append(kwargs)
    agent._logger = SimpleNamespace(
        warning=lambda *args, **kwargs: None,
        error=lambda *args, **kwargs: None,
    )
    return agent, events, flattened


@pytest.mark.asyncio
async def test_emergency_close_unknown_keeps_local_position_open(monkeypatch):
    monkeypatch.setenv("V5_POST_ORDER_RECONCILE_DELAY_S", "0")

    class Client:
        async def close_position(self, symbol, client_order_id="", **_kw):
            return None

        async def get_position(self, symbol):
            raise TimeoutError("position query")

    agent, events, flattened = _emergency_close_agent(Client())
    confirmed = await agent._emergency_close_with_evidence(context="missing stop", side="LONG")

    assert confirmed is False
    assert agent.state.position_open is True
    assert flattened == []
    assert events[-1]["event"] == "EMERGENCY_CLOSE_UNKNOWN"


@pytest.mark.asyncio
async def test_emergency_close_none_position_is_flat(monkeypatch):
    """A successful position query with no row is flat, not CLOSE_POS_UNKNOWN."""
    monkeypatch.setenv("V5_POST_ORDER_RECONCILE_DELAY_S", "0")

    class Client:
        async def close_position(self, symbol, client_order_id="", **_kw):
            return SimpleNamespace(error=None, status="FILLED", order_id=9, executed_qty=1.0)

        async def get_position(self, symbol):
            return None

    agent, events, flattened = _emergency_close_agent(Client())
    confirmed = await agent._emergency_close_with_evidence(context="turn follow", side="LONG")

    assert confirmed is True
    assert agent.state.position_open is False
    assert flattened == ["force", "confirm"]
    assert events[-1]["event"] == "EMERGENCY_CLOSE_CONFIRMED"


@pytest.mark.asyncio
async def test_emergency_close_fill_flattens_local_position(monkeypatch):
    monkeypatch.setenv("V5_POST_ORDER_RECONCILE_DELAY_S", "0")

    class Client:
        async def close_position(self, symbol, client_order_id="", **_kw):
            return SimpleNamespace(error=None, status="FILLED", order_id=7, executed_qty=1.0)

        async def get_position(self, symbol):
            return {"positionAmt": 0.0}

    agent, events, flattened = _emergency_close_agent(Client())
    confirmed = await agent._emergency_close_with_evidence(context="missing stop", side="LONG")

    assert confirmed is True
    assert agent.state.position_open is False
    assert flattened == ["force", "confirm"]
    assert events[-1]["event"] == "EMERGENCY_CLOSE_CONFIRMED"


@pytest.mark.asyncio
async def test_emergency_close_partial_keeps_residual(monkeypatch):
    monkeypatch.setenv("V5_POST_ORDER_RECONCILE_DELAY_S", "0")

    class Client:
        async def close_position(self, symbol, client_order_id="", **_kw):
            return SimpleNamespace(error=None, status="PARTIALLY_FILLED", order_id=7, executed_qty=0.1)

        async def get_position(self, symbol):
            return {"positionAmt": 0.9}

    agent, events, flattened = _emergency_close_agent(Client())
    agent.trader._position = SimpleNamespace(position_qty=1.0, confirmed=True)
    confirmed = await agent._emergency_close_with_evidence(context="missing stop", side="LONG")

    assert confirmed is False
    assert flattened == []
    assert agent.state.position_open is True
    assert abs(agent.trader._position.position_qty - 0.9) < 1e-12
    assert events[-1]["event"] == "EMERGENCY_CLOSE_UNKNOWN"


@pytest.mark.asyncio
async def test_authoritative_snapshot_adopts_without_per_symbol_query():
    from engine.live.agent import V5TradingAgent

    class Client:
        async def get_position(self, symbol):
            raise AssertionError("authoritative snapshot must avoid another query")

    adopted = []
    agent = V5TradingAgent.__new__(V5TradingAgent)
    agent.client = Client()
    agent.dry_run = False
    agent.symbol = "SOLUSDT"
    agent.leverage = 8
    agent.state_writer = None
    agent.state = SimpleNamespace(position_open=False, entry_price=0.0, unrealized_pnl=0.0)
    agent.trader = SimpleNamespace(
        _position=None,
        adopt_exchange_position=lambda **kwargs: adopted.append(kwargs),
    )
    agent._init_klines_3m = []
    agent._last_open_client_order_id = ""

    await agent.bootstrap_existing_exchange_position({
        "symbol": "SOLUSDT",
        "positionAmt": "-6.14",
        "entryPrice": "99.5",
        "markPrice": "100.2",
        "unRealizedProfit": "-4.2",
        "leverage": "18",
        "updateTime": int(time.time() * 1000),
    })

    assert agent.state.position_open is True
    assert agent.state.entry_price == 99.5
    assert adopted[0]["quantity"] == pytest.approx(6.14)
    assert str(adopted[0]["side"]).endswith("SHORT")


def test_lock_identity_includes_account_and_env():
    a = ilock.lock_identity(api_key="abc", demo=True, dry_run=False)
    b = ilock.lock_identity(api_key="xyz", demo=True, dry_run=False)
    c = ilock.lock_identity(api_key="abc", demo=False, testnet=True, dry_run=False)
    assert a != b
    assert a != c
    assert a.startswith("DEMO_BINANCE_")
    assert c.startswith("TESTNET_BINANCE_")


def test_second_acquire_fails_same_identity(tmp_path):
    ident = "DEMO_BINANCE_TEST_v5"
    first = ilock.InstanceLock(ident, lock_dir=tmp_path)
    second = ilock.InstanceLock(ident, lock_dir=tmp_path)
    assert first.try_acquire(pid=111, cmdline="python main_v5.py") is True
    assert second.try_acquire(pid=222, cmdline="python main_v5.py") is False
    assert "INSTANCE_LOCK" in "INSTANCE_LOCK_HELD " + second.describe_holder()
    first.close()
    assert second.try_acquire(pid=222, cmdline="python main_v5.py") is True
    second.close()


def test_stale_pid_does_not_block_when_os_lock_free(tmp_path):
    ident = "DEMO_BINANCE_STALE_v5"
    lock = ilock.InstanceLock(ident, lock_dir=tmp_path)
    lock.meta_path.write_text('{"pid": 1, "cmdline": "python main_v5.py"}', encoding="utf-8")
    assert lock.try_acquire(pid=os.getpid(), cmdline="python main_v5.py") is True
    lock.close()


def test_protection_empty_list_is_known_unprotected():
    snap = pt.snapshot_from_payloads([], [], symbol="ETHUSDT")
    assert snap.state == pt.KNOWN_UNPROTECTED
    assert snap.book_known is True
    assert pt.may_flatten_unprotected(snap) is True
    assert pt.may_write_stop_placed(snap) is False


def test_protection_none_and_dict_are_unknown():
    a = pt.snapshot_from_payloads(None, [], symbol="ETHUSDT")
    b = pt.snapshot_from_payloads({"code": -1}, [], symbol="ETHUSDT")
    c = pt.snapshot_from_payloads([], None, symbol="ETHUSDT")
    assert a.state == pt.UNKNOWN
    assert b.state == pt.UNKNOWN
    assert c.state == pt.UNKNOWN
    assert a.book_known is False
    assert pt.may_write_stop_placed(a) is False
    assert pt.may_flatten_unprotected(a) is False


def test_protection_matching_protected():
    orders = [{"type": "STOP_MARKET", "side": "SELL", "positionSide": "LONG", "stopPrice": "90", "origQty": "1"}]

    def matching(os_, *, side, position_side, stop_price, quantity):
        return True

    snap = pt.snapshot_from_payloads(orders, [], symbol="ETHUSDT", has_matching=matching, side="SELL")
    assert snap.state == pt.KNOWN_PROTECTED
    assert pt.may_write_stop_placed(snap) is True


def test_matching_algo_stop_is_positive_proof_when_regular_book_times_out():
    algos = [{"type": "STOP_MARKET", "side": "SELL", "positionSide": "LONG", "stopPrice": "90", "origQty": "1"}]

    def matching(os_, *, side, position_side, stop_price, quantity):
        return any(str(o.get("stopPrice")) == "90" for o in os_)

    snap = pt.snapshot_from_payloads(
        None,
        algos,
        symbol="ETHUSDT",
        has_matching=matching,
        side="SELL",
        position_side="LONG",
        stop_price=90.0,
        quantity=1.0,
    )
    assert snap.state == pt.KNOWN_PROTECTED
    assert snap.book_known is False
    assert snap.error == "NULL_RESPONSE"


def test_partial_empty_book_stays_unknown():
    snap = pt.snapshot_from_payloads(None, [], symbol="ETHUSDT", has_matching=lambda *a, **k: False)
    assert snap.state == pt.UNKNOWN
    assert snap.book_known is False


def test_confirm_queue_claim_is_single_winner(tmp_path):
    cq.configure(tmp_path)
    item = {
        "signal_id": "TIAUSDT|MR|1|SHORT|mr-4h-edge-v5",
        "symbol": "TIAUSDT",
        "side": "SHORT",
        "origin_engine": "MR",
        "created_at": time.time(),
        "created_bar_ts": 1,
        "required_confirm_bars": 1,
        "confirmed_bars": 1,
        "expires_at": time.time() + 999,
        "portfolio_snapshot_version": "v",
        "status": "CONFIRMED",
        "pending_ref_price": 1.25,
        "pending_ref_atr": 0.02,
        "zone_low": 1.23,
        "zone_high": 1.27,
    }
    cq.upsert_item(item, tmp_path)
    w1 = cq.claim_confirmed(item["signal_id"], intent_id="i1", client_order_id="c1", worker="w1", state_dir=tmp_path)
    w2 = cq.claim_confirmed(item["signal_id"], intent_id="i2", client_order_id="c2", worker="w2", state_dir=tmp_path)
    assert w1 is not None
    assert w1["status"] == "CLAIMED"
    assert w1["pending_ref_price"] == 1.25
    assert w2 is None


def test_confirm_queue_restore_skips_claimed(tmp_path):
    cq.configure(tmp_path)
    sid = "TIAUSDT|MR|1|SHORT|mr-4h-edge-v5"
    cq.upsert_item(
        {
            "signal_id": sid,
            "symbol": "TIAUSDT",
            "side": "SHORT",
            "origin_engine": "MR",
            "created_at": time.time(),
            "created_bar_ts": 1000,
            "required_confirm_bars": 1,
            "confirmed_bars": 1,
            "expires_at": time.time() + 999,
            "status": "CLAIMED",
            "client_order_id": "V5Oabc",
        },
        tmp_path,
    )
    trader = SimpleNamespace(
        _pending_signal_bar=-1,
        _position=None,
        _bar_idx=10,
        coin="TIA",
    )
    restored = cq.restore_into_trader(trader, symbol="TIAUSDT", last_completed_bar_ts_ms=2000, state_dir=tmp_path)
    assert restored is None
    assert cq.inflight_items("TIAUSDT", tmp_path)[0]["status"] == "CLAIMED"


def test_confirm_queue_restore_expires_ancient_confirmed(tmp_path):
    cq.configure(tmp_path)
    sid = "TIAUSDT|MR|1788940800000|LONG|mr-4h-edge-v5"
    cq.upsert_item(
        {
            "signal_id": sid,
            "symbol": "TIAUSDT",
            "side": "LONG",
            "origin_engine": "MR",
            "created_at": time.time() - 10 * 86400,
            "created_bar_ts": 1_788_940_800_000,
            "required_confirm_bars": 3,
            "confirmed_bars": 4896,
            "expires_at": time.time() + 999,
            "status": "CONFIRMED",
        },
        tmp_path,
    )
    trader = SimpleNamespace(_pending_signal_bar=-1, _position=None, _bar_idx=10, coin="TIA")
    assert cq.restore_into_trader(trader, symbol="TIAUSDT", last_completed_bar_ts_ms=2000, state_dir=tmp_path) is None
    loaded = [x for x in cq.load_items(tmp_path) if x["signal_id"] == sid][0]
    assert loaded["status"] == "EXPIRED"
    assert "STALE_CONFIRMED" in str(loaded.get("consume_reason") or "")


def test_confirm_queue_restore_keeps_fresh_confirmed(tmp_path):
    cq.configure(tmp_path)
    sid = "ENAUSDT|MR|1|LONG|mr-4h-edge-v5"
    now = time.time()
    cq.upsert_item(
        {
            "signal_id": sid,
            "symbol": "ENAUSDT",
            "side": "LONG",
            "origin_engine": "MR",
            "created_at": now - 120,
            "created_bar_ts": 1000,
            "required_confirm_bars": 3,
            "confirmed_bars": 3,
            "expires_at": now + 1800,
            "status": "CONFIRMED",
        },
        tmp_path,
    )
    trader = SimpleNamespace(_pending_signal_bar=-1, _position=None, _bar_idx=10, coin="ENA")
    restored = cq.restore_into_trader(trader, symbol="ENAUSDT", last_completed_bar_ts_ms=1000, state_dir=tmp_path)
    assert restored is not None
    assert trader._pending_stage == "CONFIRMED"


def test_confirm_queue_restore_keeps_recent_confirmed_despite_elapsed_4h_bars(tmp_path):
    """created_bar_ts is the 4h edge id; elapsed 3m bars must not expire a fresh CONFIRMED."""
    cq.configure(tmp_path)
    sid = "ENAUSDT|MR|1789862400000|SHORT|mr-4h-edge-v5"
    now = time.time()
    created_bar = 1_789_862_400_000
    cq.upsert_item(
        {
            "signal_id": sid,
            "symbol": "ENAUSDT",
            "side": "SHORT",
            "origin_engine": "MR",
            "created_at": now - 120,
            "created_bar_ts": created_bar,
            "required_confirm_bars": 4,
            "confirmed_bars": 4,
            "expires_at": now + 1800,
            "status": "CONFIRMED",
        },
        tmp_path,
    )
    trader = SimpleNamespace(_pending_signal_bar=-1, _position=None, _bar_idx=80, coin="ENA")
    last = created_bar + 61 * 180_000
    restored = cq.restore_into_trader(trader, symbol="ENAUSDT", last_completed_bar_ts_ms=last, state_dir=tmp_path)
    assert restored is not None
    assert trader._pending_stage == "CONFIRMED"
    loaded = [x for x in cq.load_items(tmp_path) if x["signal_id"] == sid][0]
    assert loaded["status"] == "CONFIRMED"


@pytest.mark.parametrize(
    "status",
    ["INTENT_CREATED", "SUBMITTING", "UNKNOWN", "FILLED", "CONSUMED"],
)
def test_confirm_queue_no_reopen_after_intent(tmp_path, status):
    cq.configure(tmp_path)
    sid = f"ENAUSDT|MR|1|LONG|{status}"
    cq.upsert_item(
        {
            "signal_id": sid,
            "symbol": "ENAUSDT",
            "side": "LONG",
            "origin_engine": "MR",
            "created_at": time.time(),
            "created_bar_ts": 1000,
            "required_confirm_bars": 1,
            "confirmed_bars": 4,
            "expires_at": time.time() + 999,
            "status": status,
            "client_order_id": "V5Oena",
        },
        tmp_path,
    )
    trader = SimpleNamespace(_pending_signal_bar=-1, _position=None, _bar_idx=10, coin="ENA")
    assert cq.restore_into_trader(trader, symbol="ENAUSDT", last_completed_bar_ts_ms=5000, state_dir=tmp_path) is None


def test_confirm_queue_consumes_matching_ack_intent(tmp_path):
    from engine.live.order_intent import get_store, reset_store

    reset_store()
    cq.configure(tmp_path)
    sid = "ETHUSDT|MR|1|LONG|mr"
    item = {
        "signal_id": sid,
        "symbol": "ETHUSDT",
        "side": "LONG",
        "origin_engine": "MR",
        "created_at": time.time() - 30,
        "created_bar_ts": 1,
        "required_confirm_bars": 1,
        "confirmed_bars": 1,
        "expires_at": time.time() + 600,
        "status": "INTENT_CREATED",
        "client_order_id": "V5Oeth",
    }
    cq.upsert_item(item, tmp_path)
    store = get_store(tmp_path)
    intent = store.create(signal_id=sid, client_order_id="V5Oeth", symbol="ETHUSDT", side="LONG")
    store.mark_submit_attempt(intent.intent_id, emit_event=False)
    store.update(intent.intent_id, status="ACK", order_state="ACK")
    reconciled = cq.reconcile_inflight_item(item, tmp_path)
    assert reconciled["status"] == "CONSUMED"
    assert reconciled["consume_reason"] == "ORDER_INTENT_ACK"


def test_inflight_items_consumes_ack_intent(tmp_path):
    from engine.live.order_intent import get_store, reset_store

    reset_store()
    cq.configure(tmp_path)
    sid = "AVAXUSDT|MR|1|LONG|mr"
    cq.upsert_item(
        {
            "signal_id": sid,
            "symbol": "AVAXUSDT",
            "side": "LONG",
            "origin_engine": "MR",
            "created_at": time.time() - 30,
            "created_bar_ts": 1,
            "required_confirm_bars": 2,
            "confirmed_bars": 2,
            "expires_at": time.time() + 600,
            "status": "SUBMITTING",
            "client_order_id": "V5Oavax",
        },
        tmp_path,
    )
    store = get_store(tmp_path)
    intent = store.create(signal_id=sid, client_order_id="V5Oavax", symbol="AVAXUSDT", side="LONG")
    store.mark_submit_attempt(intent.intent_id, emit_event=False)
    store.update(intent.intent_id, status="ACK", order_state="ACK")
    assert cq.inflight_items("AVAXUSDT", tmp_path) == []
    loaded = next(it for it in cq.load_items(tmp_path) if it.get("signal_id") == sid)
    assert loaded["status"] == "CONSUMED"
    assert loaded["consume_reason"] == "ORDER_INTENT_ACK"


def test_false_ack_without_submit_releases_confirm_queue(tmp_path):
    from engine.live.order_intent import get_store, reset_store

    reset_store()
    cq.configure(tmp_path)
    sid = "HYPEUSDT|MR|1788854400000|SHORT|mr-4h-edge-v5"
    item = {
        "signal_id": sid,
        "symbol": "HYPEUSDT",
        "side": "SHORT",
        "origin_engine": "MR",
        "created_at": time.time() - 4000,
        "created_bar_ts": 1,
        "required_confirm_bars": 4,
        "confirmed_bars": 12,
        "expires_at": time.time() - 100,
        "status": "INTENT_CREATED",
        "client_order_id": "V5Ofalseack",
    }
    cq.upsert_item(item, tmp_path)
    store = get_store(tmp_path)
    intent = store.create(signal_id=sid, client_order_id="V5Ofalseack", symbol="HYPEUSDT", side="SHORT")
    store.update(intent.intent_id, status="ACK", order_state="ACK")
    assert store.get(intent.intent_id).submit_attempted() is False
    reconciled = cq.reconcile_inflight_item(item, tmp_path)
    assert reconciled["status"] == "CONFIRMED"
    assert reconciled["consume_reason"] == "RELEASE_UNSUBMITTED:FALSE_ACK"
    recycled = store.create(signal_id=sid, client_order_id="V5Ofalseack", symbol="HYPEUSDT", side="SHORT")
    assert recycled.status == "PENDING"
    assert recycled.intent_id == intent.intent_id
    reset_store()


def test_confirm_queue_fails_reused_coid_owned_by_other_signal(tmp_path):
    from engine.live.order_intent import get_store, reset_store

    reset_store()
    cq.configure(tmp_path)
    old_sid = "XMRUSDT|MR|1|LONG|mr"
    new_sid = "XMRUSDT|MR|2|SHORT|mr"
    store = get_store(tmp_path)
    intent = store.create(signal_id=old_sid, client_order_id="V5Oxmr", symbol="XMRUSDT", side="LONG")
    store.update(intent.intent_id, status="ACK", order_state="ACK")
    item = {
        "signal_id": new_sid,
        "symbol": "XMRUSDT",
        "side": "SHORT",
        "origin_engine": "MR",
        "created_at": time.time() - 30,
        "created_bar_ts": 2,
        "required_confirm_bars": 1,
        "confirmed_bars": 1,
        "expires_at": time.time() + 600,
        "status": "INTENT_CREATED",
        "client_order_id": "V5Oxmr",
    }
    cq.upsert_item(item, tmp_path)
    reconciled = cq.reconcile_inflight_item(item, tmp_path)
    assert reconciled["status"] == "FAILED"
    assert reconciled["consume_reason"].startswith("COID_OWNERSHIP_MISMATCH:")


def test_unsubmitted_balance_fail_cannot_revive_stale_confirm_queue(tmp_path):
    from engine.live.order_intent import get_store, reset_store

    reset_store()
    cq.configure(tmp_path)
    sid = "HYPEUSDT|MR|1788854400000|SHORT|mr-4h-edge-v5"
    item = {
        "signal_id": sid,
        "symbol": "HYPEUSDT",
        "side": "SHORT",
        "origin_engine": "MR",
        "created_at": time.time() - 4000,
        "created_bar_ts": 1,
        "required_confirm_bars": 4,
        "confirmed_bars": 12,
        "expires_at": time.time() - 100,
        "status": "INTENT_CREATED",
        "client_order_id": "V5Ohype",
    }
    cq.upsert_item(item, tmp_path)
    store = get_store(tmp_path)
    intent = store.create(signal_id=sid, client_order_id="V5Ohype", symbol="HYPEUSDT", side="SHORT")
    store.mark_status(intent.intent_id, "FAILED", order_state="FAILED")
    released = cq.release_unsubmitted_claim(sid, reason="BALANCE_UNKNOWN:TimeoutError", state_dir=tmp_path)
    assert released is not None
    assert released["status"] == "CONFIRMED"
    assert float(released["expires_at"]) > time.time()
    claimed = cq.claim_confirmed(sid, intent_id="i2", client_order_id="V5Ohype", worker="w2", state_dir=tmp_path)
    assert claimed is None
    saved = [x for x in cq.load_items(tmp_path) if x["signal_id"] == sid][0]
    assert saved["status"] == "EXPIRED"
    assert saved["consume_reason"].endswith("SIGNAL_MAX_AGE")
    reset_store()


def test_reconcile_unsubmitted_failed_intent_returns_confirmed(tmp_path):
    from engine.live.order_intent import get_store, reset_store

    reset_store()
    cq.configure(tmp_path)
    sid = "LTCUSDT|MR|1788854400000|SHORT|mr-4h-edge-v5"
    item = {
        "signal_id": sid,
        "symbol": "LTCUSDT",
        "side": "SHORT",
        "origin_engine": "MR",
        "created_at": time.time() - 120,
        "created_bar_ts": 1,
        "required_confirm_bars": 4,
        "confirmed_bars": 4,
        "expires_at": time.time() + 600,
        "status": "INTENT_CREATED",
        "client_order_id": "V5Oltc",
    }
    cq.upsert_item(item, tmp_path)
    store = get_store(tmp_path)
    intent = store.create(signal_id=sid, client_order_id="V5Oltc", symbol="LTCUSDT", side="SHORT")
    store.mark_status(intent.intent_id, "FAILED", order_state="FAILED")
    reconciled = cq.reconcile_inflight_item(item, tmp_path)
    assert reconciled["status"] == "CONFIRMED"
    assert str(reconciled.get("consume_reason") or "").startswith("RELEASE_UNSUBMITTED:")
    trader = SimpleNamespace(_pending_signal_bar=-1, _position=None, _bar_idx=20, coin="LTC")
    restored = cq.restore_into_trader(trader, symbol="LTCUSDT", last_completed_bar_ts_ms=5000, state_dir=tmp_path)
    assert restored is not None
    assert trader._pending_stage == "CONFIRMED"
    reset_store()


def test_release_unsubmitted_keeps_submitted_intent(tmp_path):
    from engine.live.order_intent import get_store, reset_store

    reset_store()
    cq.configure(tmp_path)
    sid = "ETHUSDT|MR|1|LONG|mr"
    item = {
        "signal_id": sid,
        "symbol": "ETHUSDT",
        "side": "LONG",
        "origin_engine": "MR",
        "created_at": time.time() - 30,
        "created_bar_ts": 1,
        "required_confirm_bars": 1,
        "confirmed_bars": 1,
        "expires_at": time.time() + 600,
        "status": "SUBMITTING",
        "client_order_id": "V5Oeth2",
    }
    cq.upsert_item(item, tmp_path)
    store = get_store(tmp_path)
    intent = store.create(signal_id=sid, client_order_id="V5Oeth2", symbol="ETHUSDT", side="LONG")
    store.mark_submit_attempt(intent.intent_id, emit_event=False)
    assert cq.release_unsubmitted_claim(sid, reason="BALANCE_UNKNOWN", state_dir=tmp_path) is None
    loaded = [x for x in cq.load_items(tmp_path) if x["signal_id"] == sid][0]
    assert loaded["status"] == "SUBMITTING"
    reset_store()


def test_consumed_survives_close_restart(tmp_path):
    cq.configure(tmp_path)
    sid = "OPUSDT|MR|1|LONG|mr"
    cq.upsert_item(
        {
            "signal_id": sid,
            "symbol": "OPUSDT",
            "side": "LONG",
            "origin_engine": "MR",
            "created_at": time.time(),
            "created_bar_ts": 1,
            "required_confirm_bars": 1,
            "confirmed_bars": 1,
            "expires_at": time.time() + 999,
            "status": "CONFIRMED",
        },
        tmp_path,
    )
    assert cq.claim_confirmed(sid, worker="w", state_dir=tmp_path)
    cq.mark_consumed(sid, reason="FILLED", state_dir=tmp_path)
    trader = SimpleNamespace(_pending_signal_bar=-1, _position=None, _bar_idx=3, coin="OP")
    assert cq.restore_into_trader(trader, symbol="OPUSDT", state_dir=tmp_path) is None
    loaded = [x for x in cq.load_items(tmp_path) if x["signal_id"] == sid][0]
    assert loaded["status"] == "CONSUMED"
    assert loaded["consume_reason"] == "FILLED"


def test_mr_capital_exception_does_not_fallback_to_risk_pct():
    evt = _evt(position_risk_pct=0.01, engine_source="MR")
    d = resolve_open_sizing(
        evt,
        entry_price=100.0,
        stop_distance=1.0,
        balance=5000.0,
        capital_notional=None,
        capital_error="boom",
        capital_enforce=True,
    )
    assert d.ok is False
    assert "CAPITAL_SIZING_REQUIRED" in d.reason


def test_mr_topology_notional_used_when_capital_ok():
    evt = _evt(position_risk_pct=0.01, engine_source="MR")
    d = resolve_open_sizing(
        evt,
        entry_price=100.0,
        stop_distance=1.0,
        balance=5000.0,
        capital_notional=4200.0,
        capital_error="",
        capital_enforce=True,
    )
    assert d.ok is True
    assert d.mode == "capital_topology"
    assert abs(d.notional - 4200.0) < 1e-9


def test_explicit_target_denied_for_mr():
    evt = _evt(engine_source="MR", target_notional_usd=9000.0)
    d = resolve_open_sizing(
        evt, entry_price=100.0, stop_distance=1.0, balance=5000.0,
        capital_notional=3500.0, capital_enforce=True,
    )
    assert d.ok is False
    assert "SIZING_SOURCE_DENIED" in d.reason


def test_trend_requires_allocator_fields():
    evt = _evt(engine_source="TREND", position_risk_pct=0.01, target_notional_usd=8000.0)
    assert trend_explicit_authorized(evt) is False
    d = resolve_open_sizing(
        evt, entry_price=100.0, stop_distance=1.0, balance=5000.0,
        capital_notional=3500.0, capital_enforce=True,
    )
    assert d.ok is False
    evt2 = _evt(
        engine_source="TREND",
        target_notional_usd=300.0,
        target_leverage=20,
        sizing_source=TREND_ALLOCATOR,
        trend_event_id="evt-1",
        decision_revision="dec-1",
        position_risk_pct=0.01,
    )
    d2 = resolve_open_sizing(
        evt2, entry_price=100.0, stop_distance=1.0, balance=5000.0,
        capital_notional=1.0, capital_enforce=True,
    )
    assert d2.ok is True
    assert d2.mode == TREND_ALLOCATOR
    assert abs(d2.notional - 300.0) < 1e-9


def test_trend_continuation_uses_capital_topology_with_identity():
    evt = _evt(
        engine_source="TREND",
        sizing_source=TREND_CONTINUATION_TOPOLOGY,
        trend_event_id="continuation-1",
        decision_revision="portfolio-v1",
        position_risk_pct=0.0,
    )
    d = resolve_open_sizing(
        evt,
        entry_price=100.0,
        stop_distance=2.0,
        balance=280.0,
        capital_notional=560.0,
        capital_enforce=True,
    )
    assert d.ok is True
    assert d.mode == TREND_CONTINUATION_TOPOLOGY
    assert d.notional == 560.0
    assert d.quantity == 5.6


def test_trend_continuation_missing_identity_is_rejected():
    evt = _evt(
        engine_source="TREND",
        sizing_source=TREND_CONTINUATION_TOPOLOGY,
        decision_revision="portfolio-v1",
    )
    d = resolve_open_sizing(
        evt,
        entry_price=100.0,
        stop_distance=2.0,
        balance=280.0,
        capital_notional=560.0,
        capital_enforce=True,
    )
    assert d.ok is False
    assert d.reason == "TREND_SIZING_SOURCE_REQUIRED"


def test_reconstruct_preserves_trend_sizing_identity():
    from engine.live.order_intent import reconstruct_trade_event, snapshot_trade_event

    evt = _evt(
        engine_source="TREND",
        sizing_source=TREND_CONTINUATION_TOPOLOGY,
        trend_event_id="continuation-1",
        decision_revision="portfolio-v1",
        target_notional_usd=0.0,
        target_quantity=0.0,
        target_leverage=20,
    )
    snap = snapshot_trade_event(evt, evt_side="LONG")
    rec = reconstruct_trade_event(snap)
    assert rec.sizing_source == TREND_CONTINUATION_TOPOLOGY
    assert rec.trend_event_id == "continuation-1"
    assert rec.decision_revision == "portfolio-v1"
    assert rec.target_leverage == 20
    d = resolve_open_sizing(
        rec,
        entry_price=100.0,
        stop_distance=2.0,
        balance=280.0,
        capital_notional=40.0,
        capital_enforce=True,
    )
    assert d.ok is True, d.reason
    assert d.mode == TREND_CONTINUATION_TOPOLOGY


def test_fast_probe_continuation_uses_probe_mult(monkeypatch):
    monkeypatch.setenv("V5_ORTHO_PROBE_MULT", "0.12")
    evt = _evt(
        engine_source="TREND",
        sizing_source=TREND_CONTINUATION_TOPOLOGY,
        trend_event_id="probe-1",
        decision_revision="portfolio-v1",
        entry_mode="FAST_PROBE",
        position_risk_pct=0.0,
    )
    d = resolve_open_sizing(
        evt,
        entry_price=100.0,
        stop_distance=2.0,
        balance=280.0,
        capital_notional=560.0,
        capital_enforce=True,
    )
    assert d.ok is True
    assert abs(d.notional - 67.2) < 1e-9
    assert abs(d.quantity - 0.672) < 1e-9
    full = _evt(
        engine_source="TREND",
        sizing_source=TREND_CONTINUATION_TOPOLOGY,
        trend_event_id="cont-1",
        decision_revision="portfolio-v1",
        entry_mode="",
    )
    d_full = resolve_open_sizing(
        full,
        entry_price=100.0,
        stop_distance=2.0,
        balance=280.0,
        capital_notional=560.0,
        capital_enforce=True,
    )
    assert d_full.notional == 560.0


def test_trend_notional_capped_by_wallet_margin():
    evt = _evt(
        engine_source="TREND",
        target_notional_usd=8000.0,
        target_leverage=1,
        sizing_source=TREND_ALLOCATOR,
        trend_event_id="evt-1",
        decision_revision="dec-1",
    )
    d = resolve_open_sizing(
        evt, entry_price=100.0, stop_distance=1.0, balance=5000.0,
        capital_notional=1.0, capital_enforce=True,
    )
    assert d.ok is False
    assert d.reason == "TREND_NOTIONAL_CAP"


def test_unknown_engine_source_rejected():
    evt = _evt(engine_source="MYSTERY", position_risk_pct=0.05)
    d = resolve_open_sizing(
        evt, entry_price=100.0, stop_distance=1.0, balance=5000.0,
        capital_notional=None, capital_enforce=True, capital_error="x",
    )
    assert d.ok is False


def test_btc_observer_only_blocks_new_opens(monkeypatch):
    from engine.orthogonal.constants import btc_open_block_reason

    monkeypatch.delenv("V5_ALLOW_BTC_TRADING", raising=False)
    assert btc_open_block_reason("BTCUSDT") == "BTC_OBSERVER_ONLY"
    assert btc_open_block_reason("ETHUSDT") == ""
    monkeypatch.setenv("V5_ALLOW_BTC_TRADING", "1")
    assert btc_open_block_reason("BTCUSDT") == ""


def _reconcile_agent(*, position_open=True, fill_age_s=1000.0):
    from engine.live.agent import V5TradingAgent

    agent = V5TradingAgent.__new__(V5TradingAgent)
    events = []
    flattened = []
    old = time.time() - float(fill_age_s)
    agent.dry_run = False
    agent.symbol = "ORDIUSDT"
    agent.state = SimpleNamespace(
        position_open=position_open, entry_price=4.12, unrealized_pnl=-1.0, entry_omega=1.7,
    )
    agent.trader = SimpleNamespace(
        _position=SimpleNamespace(
            side="SHORT", position_qty=112.8, entry_price=4.12, entry_time=old, risk_distance=0.13,
        ),
        has_position=True,
        force_flatten=lambda: flattened.append("force"),
        confirm_flatten_complete=lambda: flattened.append("confirm"),
    )
    agent._last_open_fill_ts = old
    agent.state_writer = SimpleNamespace(
        _state=SimpleNamespace(exchange_positions={"ORDIUSDT": object()}),
        record_execution_event=lambda rec: events.append(rec),
        flush=lambda: events.append("flush"),
    )
    agent._logger = SimpleNamespace(warning=lambda *a, **k: None, error=lambda *a, **k: None)
    agent._local_open_snapshot = lambda: ("SHORT", 112.8, 4.12, old, 0.13)
    return agent, events, flattened


@pytest.mark.asyncio
async def test_reconcile_clears_ghost_when_book_flat_without_pnl(monkeypatch):
    from engine.live import incident_sm

    incident_sm.reset_for_tests()
    monkeypatch.setattr("engine.live.position_caps.is_closing", lambda sym: False)
    agent, events, flattened = _reconcile_agent()

    async def _recon(**kw):
        return "no_evidence"

    async def _cancel(**kw):
        events.append("cancel")

    agent._reconstruct_exchange_close = _recon
    agent._cancel_orders = _cancel
    ok = await agent.reconcile_against_authoritative_book({})
    assert ok is True
    assert agent.state.position_open is False
    assert flattened == ["force", "confirm"]
    assert "cancel" in events
    assert any(isinstance(e, dict) and e.get("event") == "POSITION_RECONCILE_CLEARED" for e in events)


@pytest.mark.asyncio
async def test_reconcile_clears_ghost_when_fill_fetch_held(monkeypatch):
    from engine.live import incident_sm

    incident_sm.reset_for_tests()
    monkeypatch.setattr("engine.live.position_caps.is_closing", lambda sym: False)
    agent, events, flattened = _reconcile_agent()

    async def _recon(**kw):
        return "held"

    async def _cancel(**kw):
        events.append("cancel")

    agent._reconstruct_exchange_close = _recon
    agent._cancel_orders = _cancel
    ok = await agent.reconcile_against_authoritative_book({})
    assert ok is True
    assert agent.state.position_open is False
    assert "force" in flattened
    assert any(isinstance(e, dict) and e.get("event") == "POSITION_RECONCILE_CLEARED" for e in events)


@pytest.mark.asyncio
async def test_reconcile_holds_when_position_api_unknown(monkeypatch):
    from engine.live import incident_sm

    incident_sm.reset_for_tests()
    incident_sm.note_position_unknown("positions_fetch_not_ok")
    monkeypatch.setattr("engine.live.position_caps.is_closing", lambda sym: False)
    agent, events, flattened = _reconcile_agent()

    async def _recon(**kw):
        raise AssertionError("must not reconstruct while position API is unknown")

    agent._reconstruct_exchange_close = _recon
    ok = await agent.reconcile_against_authoritative_book({})
    assert ok is False
    assert agent.state.position_open is True
    assert flattened == []
    incident_sm.reset_for_tests()


def test_rejected_trail_replace_does_not_retire_the_live_stop():
    from engine.live.exec_safety import stops_to_retire_after_ack

    resting = [{"algoId": 4001, "clientAlgoId": "OLD_STOP", "stopPrice": "1.90"}]
    assert stops_to_retire_after_ack(resting, new_order_id=0, new_client_id="") == resting
    retired = stops_to_retire_after_ack(
        resting + [{"algoId": 4002, "clientAlgoId": "NEW_STOP"}],
        new_order_id=4002,
        new_client_id="NEW_STOP",
    )
    assert [o["algoId"] for o in retired] == [4001]
