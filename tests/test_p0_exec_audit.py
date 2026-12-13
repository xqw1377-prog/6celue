"""P0 execution audit: Trend COID, open reconcile, close residual, cluster risk."""
from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from engine.live.exec_safety import classify_open_reconcile, close_result_is_filled, intent_binding_blocks
from engine.live.mr_cluster import planned_stop_risk_usd, unit_risk_usd
from engine.live.order_intent import CoidCollisionError, get_store, reset_store
from engine.live.order_worker import OrderWorker
from engine.orthogonal.decision_engine import DE_TREND_HIGH
from engine.trend.capital import STAGE_FAST, TrendLeg
from engine.trend.engine import reset_trend_engine_for_tests
from engine.trend.intent_keys import trend_client_order_id, trend_intent_key
from engine.trend.live_runner import persist_trend_open_intent
from engine.trend.mandate import TrendMandate
from engine.live.agent import V5TradingAgent
from engine.trader import TradeEvent, EventType, Side


def _major_mandate() -> TrendMandate:
    return TrendMandate(
        trend_event_id="major_trend_up_1789700000000_abcdef12",
        direction="LONG",
        trend_level="HIGH",
        risk_budget_multiplier=1.0,
        leverage_cap_multiplier=1.0,
        max_symbols=4,
        close_barrier="PASSED",
        decision_state=DE_TREND_HIGH,
        decision_id="rev1",
        evidence_snapshot={},
    )


def _leg(symbol: str) -> TrendLeg:
    return TrendLeg(symbol, "LEADER", "LONG", STAGE_FAST, 0.35, 0.175, 0.012, 1.0)


def test_trend_coids_unique_across_major_event_symbols(tmp_path: Path, monkeypatch):
    monkeypatch.setenv("V5_TREND_SHADOW", "0")
    monkeypatch.setenv("V5_ALLOW_BTC_TRADING", "1")
    reset_store()
    reset_trend_engine_for_tests()
    get_store(tmp_path)
    m = _major_mandate()
    keys = []
    coids = []
    for sym in ("ETHUSDT", "SOLUSDT", "BNBUSDT"):
        k = persist_trend_open_intent(mandate=m, leg=_leg(sym), state_dir=tmp_path, price=100.0, enqueue=False)
        assert k, f"persist failed for {sym}"
        keys.append(k)
        coids.append(trend_client_order_id(k, symbol=sym, direction="LONG", stage=STAGE_FAST))
    assert len(set(keys)) == 3
    assert len(set(coids)) == 3
    store = get_store(tmp_path)
    rows = [i for i in store.all() if i.origin_engine == "TREND"]
    assert len(rows) == 3
    assert {i.symbol for i in rows} == {"ETHUSDT", "SOLUSDT", "BNBUSDT"}
    for it in rows:
        assert intent_binding_blocks(it) == (False, "")


def test_store_create_raises_on_coid_collision(tmp_path: Path):
    reset_store()
    store = get_store(tmp_path)
    store.create(
        signal_id="a|ETHUSDT|LONG|FAST|r1",
        client_order_id="TRDCOLLIDE0000000000000000000001",
        symbol="ETHUSDT",
        side="LONG",
        emit_event=False,
    )
    with pytest.raises(CoidCollisionError):
        store.create(
            signal_id="a|SOLUSDT|LONG|FAST|r1",
            client_order_id="TRDCOLLIDE0000000000000000000001",
            symbol="SOLUSDT",
            side="LONG",
            emit_event=False,
        )


def test_classify_open_reconcile_never_acks_new_expired_partial():
    assert classify_open_reconcile(order_status="NEW", position_query_ok=True, position_amt=0.0) == "UNKNOWN"
    assert classify_open_reconcile(order_status="EXPIRED", executed_qty=0.0, position_query_ok=True, position_amt=0.0) == "FAILED"
    assert classify_open_reconcile(order_status="PARTIALLY_FILLED", executed_qty=0.1, position_query_ok=True, position_amt=0.1) == "UNKNOWN"
    assert classify_open_reconcile(order_status="FILLED", executed_qty=1.0, position_query_ok=True, position_amt=1.0) == "ACK"
    assert classify_open_reconcile(order_status="FILLED", executed_qty=1.0, position_query_ok=False) == "UNKNOWN"


@pytest.mark.asyncio
async def test_reconcile_new_expired_partial_not_ack(tmp_path: Path):
    reset_store()
    store = get_store(tmp_path)

    class _Exch:
        def __init__(self, status: str):
            self.status = status
            self.positions = {"ENAUSDT": {"positionAmt": 0.0}}

        async def lookup_filled_order_by_client_id(self, symbol, client_order_id, *, limit=80):
            return None

        async def get_all_orders(self, symbol, limit=80):
            return [{"clientOrderId": getattr(self, "orders_coid", "V5Otestcoid"), "status": self.status, "executedQty": "0.1" if self.status == "PARTIALLY_FILLED" else "0"}]

        async def get_position(self, symbol):
            return self.positions.get(symbol) or {"positionAmt": 0.0}

    for st in ("NEW", "EXPIRED", "PARTIALLY_FILLED"):
        reset_store()
        store = get_store(tmp_path)
        coid = f"V5O{st[:8].lower()}coidxxxxxxxxxxxxxxxx"[:36]
        it = store.create(
            signal_id=f"ENAUSDT|MR|{st}|LONG",
            client_order_id=coid,
            symbol="ENAUSDT",
            side="LONG",
            origin_engine="MR",
            emit_event=False,
        )
        store.mark_submit_attempt(it.intent_id)
        exch = _Exch(st)
        exch.orders_coid = coid
        if st == "PARTIALLY_FILLED":
            exch.positions["ENAUSDT"] = {"positionAmt": 0.1}
        agent = SimpleNamespace(symbol="ENAUSDT", state=SimpleNamespace(position_open=False), trader=SimpleNamespace(abort_open=lambda: None))
        worker = OrderWorker(store, agents={"ENAUSDT": agent}, client=exch)
        rec = await worker.reconcile(store.get(it.intent_id), agent)
        assert rec.status != "ACK", st
        assert rec.status == "UNKNOWN" or (st == "EXPIRED" and rec.status == "FAILED")


@pytest.mark.asyncio
async def test_close_partial_does_not_flatten(tmp_path: Path):
    reset_store()
    store = get_store(tmp_path)
    it = store.create(
        signal_id="ETHUSDT|TREND_EXIT|partial",
        client_order_id="V5Cethp",
        symbol="ETHUSDT",
        side="LONG",
        origin_engine="TREND",
        entry_mode="TREND_EXIT",
        evt_snapshot={"intent_kind": "TREND_EXIT", "reduce_only": True},
        emit_event=False,
    )
    flattened = {"n": 0}
    pos = SimpleNamespace(position_qty=1.0, confirmed=True)

    class _Cli:
        async def close_position(self, symbol, client_order_id="", **_kw):
            return SimpleNamespace(error="", status="PARTIALLY_FILLED", executed_qty=0.1, order_id=9)

        async def get_position(self, symbol):
            return {"positionAmt": 0.9}

    class _Trader:
        _position = pos

        def force_flatten(self):
            flattened["n"] += 1

        def confirm_flatten_complete(self):
            pass

    agent = SimpleNamespace(client=_Cli(), trader=_Trader(), symbol="ETHUSDT", state=SimpleNamespace(position_open=True))
    worker = OrderWorker(store, agents={"ETHUSDT": agent}, client=_Cli())
    out = await worker.execute_close(it, agent)
    assert out.status == "UNKNOWN"
    assert flattened["n"] == 0
    assert abs(pos.position_qty - 0.9) < 1e-12
    assert agent.state.position_open is True


def test_planned_cluster_risk_not_one_percent_fallback(monkeypatch):
    monkeypatch.setenv("V5_LIVE_RISK_PCT", "0.02")
    wallet = 7000.0
    unit = unit_risk_usd(wallet)
    assert abs(unit - 140.0) < 1e-9
    # Pre-sizing admission estimate is the uncapped slot exposure, not a 1% fallback.
    planned = planned_stop_risk_usd(entry=100.0, stop=98.0, qty=0.0, wallet=wallet, leverage=30)
    assert planned > unit * 2
    capped = planned_stop_risk_usd(entry=100.0, stop=98.0, qty=0.0, wallet=wallet, leverage=30, cap_to_unit=True)
    assert 0 < capped <= unit + 1e-9


def test_mr_unit_has_no_dollar_floor_above_cap(monkeypatch):
    monkeypatch.setenv("V5_LIVE_RISK_PCT", "0.02")
    assert abs(unit_risk_usd(200.0) - 4.0) < 1e-9
    monkeypatch.delenv("V5_LIVE_RISK_PCT", raising=False)
    monkeypatch.delenv("RISK_PER_TRADE_PCT", raising=False)
    assert abs(unit_risk_usd(200.0) - 2.0) < 1e-9


def test_live_fill_reprices_stop_from_fill_not_bar_open():
    evt = TradeEvent(
        event=EventType.OPEN_LONG,
        coin="DOGE",
        timestamp="1",
        bar_index=1,
        side=Side.LONG,
        entry_price=0.08,
        entry_price_raw=0.08,
        stop_loss=0.07,
        risk_distance=0.01,
    )
    pos = SimpleNamespace(entry_price=0.08, entry_price_raw=0.08, stop_loss=0.07, risk_distance=0.01)
    agent = SimpleNamespace(trader=SimpleNamespace(_position=pos), state=SimpleNamespace(entry_price=0.08, last_price=0.084))
    px = V5TradingAgent._apply_live_fill_price(agent, evt, fill_price=0.0842, evt_side="LONG")
    assert abs(px - 0.0842) < 1e-12
    assert abs(evt.entry_price - 0.0842) < 1e-12
    assert abs(evt.stop_loss - (0.0842 - 0.01)) < 1e-12
    assert abs(pos.stop_loss - evt.stop_loss) < 1e-12


def test_close_partial_status_is_not_filled():
    assert close_result_is_filled(SimpleNamespace(error="", executed_qty=0.1, status="PARTIALLY_FILLED", order_id=1)) is False
    assert close_result_is_filled(SimpleNamespace(error="", executed_qty=1.0, status="FILLED", order_id=1)) is True


def test_trend_intent_key_still_includes_symbol_stage():
    k1 = trend_intent_key(
        trend_event_id="major_trend_up_1789700000000_abcdef12",
        symbol="ETHUSDT",
        direction="LONG",
        capital_stage="FAST_ENTRY",
        decision_revision="rev1",
    )
    k2 = trend_intent_key(
        trend_event_id="major_trend_up_1789700000000_abcdef12",
        symbol="SOLUSDT",
        direction="LONG",
        capital_stage="FAST_ENTRY",
        decision_revision="rev1",
    )
    assert "ETHUSDT" in k1 and "SOLUSDT" in k2
    assert trend_client_order_id(k1) != trend_client_order_id(k2)
    assert len(trend_client_order_id(k1)) <= 36
