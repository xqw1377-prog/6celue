"""A refused close that finds a flat book is not a strategy fill."""
from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace

import pytest

from engine.exit_audit import exit_auditor
from exchange.binance_client import OrderResult
from engine.live.agent import V5TradingAgent
from engine.live.hold_trail_skip import (
    bind_adopted_lifecycle,
    note_dynamic_trail_skip,
    note_hold_trail_exit,
    note_hold_trail_fill,
)
from engine.live.protection_sm import ExitSend
from engine.orthogonal.directional_guard import DirectionalGuardManager, GuardEvidence, GuardSnapshot
from engine.trader import Bar, EventType, OpenPosition, Side, TradeEvent, V4LiveTrader


def _writer(tmp_path):
    now = time.time()
    st = SimpleNamespace(
        positions_book_status="AUTHORITATIVE",
        positions_book_ts=now,
        balance=SimpleNamespace(total_balance=200.0, available_balance=200.0, unrealized_pnl=0.0, sync_ok=True, timestamp=now),
        exchange_positions={},
        trades=[],
        agents={},
        execution_events=[],
    )
    return SimpleNamespace(_state=st, _dir=str(tmp_path), record_trade=lambda t: None, flush=lambda: None)


def _trader():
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
        risk_pct=0.02,
        cost_per_side=0.0006,
    )
    t._bar_idx = 4
    t._cur_ts_ms = 1_700_000_000_000
    return t


def _rows(tmp_path):
    path = tmp_path / "aligned_hold_trail_skip.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


def _arm_audit(tmp_path):
    exit_auditor._pending.clear()
    exit_auditor.records.clear()
    exit_auditor._log_path_live = tmp_path / "exit_audit_live.jsonl"
    exit_auditor._log_path_replay = tmp_path / "exit_audit_replay.jsonl"
    exit_auditor.reset_runtime_ledger()


def _close_agent(
    tmp_path,
    trader,
    sent: ExitSend,
    evt: TradeEvent | None = None,
    learn_calls: list | None = None,
    *,
    execute: bool = True,
):
    class Client:
        async def get_position(self, symbol):
            return {"symbol": symbol, "positionAmt": 0}

        async def get_open_orders(self, symbol):
            return []

        async def get_open_algo_orders(self, symbol):
            return []

    agent = V5TradingAgent("ETHUSDT", trader, Client(), dry_run=False, leverage=20, state_writer=_writer(tmp_path))

    async def _sent(*_a, **_k):
        return sent

    async def noop(*_a, **_k):
        return None

    agent._guarded_close = _sent
    agent._cleanup_residual_protective_orders = noop
    agent._sync_dashboard_state_after_trade = noop
    import engine.learning_loop as learning

    previous = learning.learning_loop.on_trade_result

    def _learn(*_a, **k):
        if learn_calls is not None:
            learn_calls.append(k)

    learning.learning_loop.on_trade_result = _learn
    if evt is None:
        evt = TradeEvent(
            event=EventType.CLOSE_STOP,
            coin="ETH",
            timestamp="t",
            bar_index=2,
            side=Side.LONG,
            entry_price=100.0,
            close_price=99.0,
            stop_loss=99.0,
            risk_distance=1.0,
            pnl_r=-0.2,
        )
        setattr(evt, "audit_exit_request_id", "ex-default")
    try:
        if execute:
            asyncio.run(agent._handle_close(evt))
    finally:
        learning.learning_loop.on_trade_result = previous
    return agent


def _long(trader, tmp_path, *, qty: float = 1.0):
    trader._state_dir = tmp_path
    trader._position = OpenPosition(
        side=Side.LONG,
        entry_bar=1,
        entry_price=100.0,
        entry_price_raw=100.0,
        stop_loss=99.0,
        risk_distance=1.0,
        best_r=0.4,
        position_qty=qty,
        confirmed=True,
    )
    trader._position.position_lifecycle_id = "life-long"
    note_dynamic_trail_skip(trader, reason="mark_dynamic_trail", mark_price=100.4, now=1_000_000.0)
    note_hold_trail_exit(trader, exit_reason="CLOSE_STOP", pnl_r=-0.2, lifecycle_id="life-long", now=1_000_010.0)


def test_refused_close_on_a_flat_book_is_not_a_fill(tmp_path, monkeypatch):
    exit_auditor._pending.clear()
    exit_auditor.records.clear()
    exit_auditor._log_path_live = tmp_path / "exit_audit_live.jsonl"
    exit_auditor._log_path_replay = tmp_path / "exit_audit_replay.jsonl"
    exit_auditor.record_exit(
        "ETH",
        "LONG",
        pnl_r=-0.2,
        exit_reason="CLOSE_STOP",
        source="live",
        verified=False,
    )
    trader = _trader()
    trader._state_dir = tmp_path
    trader._position = OpenPosition(
        side=Side.LONG,
        entry_bar=1,
        entry_price=100.0,
        entry_price_raw=100.0,
        stop_loss=99.0,
        risk_distance=1.0,
        best_r=0.4,
        confirmed=True,
    )
    trader._position.position_lifecycle_id = "life-long"
    note_dynamic_trail_skip(trader, reason="mark_dynamic_trail", mark_price=100.4, now=1_000_000.0)
    note_hold_trail_exit(trader, exit_reason="CLOSE_STOP", pnl_r=-0.2, lifecycle_id="life-long", now=1_000_010.0)

    class Client:
        async def get_position(self, symbol):
            return {"symbol": symbol, "positionAmt": 0}

        async def get_open_orders(self, symbol):
            return []

        async def get_open_algo_orders(self, symbol):
            return []

    agent = V5TradingAgent("ETHUSDT", trader, Client(), dry_run=False, leverage=20, state_writer=_writer(tmp_path))
    agent._last_open_client_order_id = "some-other-order"

    async def refused(*_a, **_k):
        return ExitSend("REFUSED", why="not_sent", side="LONG", coid="C-refused")

    async def noop(*_a, **_k):
        return None

    agent._guarded_close = refused
    agent._cleanup_residual_protective_orders = noop
    agent._sync_dashboard_state_after_trade = noop
    evt = TradeEvent(
        event=EventType.CLOSE_STOP,
        coin="ETH",
        timestamp="t",
        bar_index=2,
        side=Side.LONG,
        entry_price=100.0,
        close_price=99.0,
        stop_loss=99.0,
        risk_distance=1.0,
        pnl_r=-0.2,
    )
    asyncio.run(agent._handle_close(evt))
    kinds = [row["kind"] for row in _rows(tmp_path)]
    assert "fill" not in kinds
    assert "verified" not in kinds
    assert "FLAT_UNATTRIBUTED" in kinds
    assert exit_auditor._pending.get("ETH") is None
    assert all(not r.verified or r.exit_reason != "CLOSE_STOP" for r in exit_auditor.records)


def test_partial_protection_is_not_a_full_stop(tmp_path, monkeypatch):
    def partial(_symbol, _side, now=None):
        return {"status": "PARTIAL", "trigger": 98.0, "covered": 0.4, "ts": 50.0}

    monkeypatch.setattr("engine.live.portfolio_risk_budget.confirmed_stop", partial)
    trader = _trader()
    trader._state_dir = tmp_path
    trader._position = OpenPosition(
        side=Side.LONG,
        entry_bar=1,
        entry_price=100.0,
        entry_price_raw=100.0,
        stop_loss=99.0,
        risk_distance=1.0,
        position_qty=1.0,
        confirmed=True,
    )
    trader._position.position_lifecycle_id = "life-long"
    note_dynamic_trail_skip(trader, reason="mark_dynamic_trail", mark_price=100.2, now=1_000_000.0)
    row = _rows(tmp_path)[0]
    assert row["protection_status"] == "PARTIAL"
    assert row["protection_full"] is False
    assert row["exchange_stop"] is None
    assert row["protection_price"] == pytest.approx(98.0)
    assert row["protection_covered_qty"] == pytest.approx(0.4)
    assert row["protection_position_qty"] == pytest.approx(1.0)


def test_same_fields_at_another_time_get_another_snapshot_id():
    DirectionalGuardManager.reset()
    mgr = DirectionalGuardManager.get()
    snap = GuardSnapshot(guard_state="OFF", blocked_side="", block_reason="", mr_lean="NONE")
    mgr.replace_snapshot(snap)
    first = mgr.decision_identity()
    mgr.replace_snapshot(snap)
    second = mgr.decision_identity()
    assert first["guard_snapshot_id"] != second["guard_snapshot_id"]
    assert first["guard_snapshot_id"] != "unknown"
    assert second["decision_produced_at"] >= first["decision_produced_at"]


def test_adopt_without_an_open_order_stays_unknown_and_does_not_join_another_fill(tmp_path):
    trader = _trader()
    trader._state_dir = tmp_path
    trader._position = OpenPosition(
        side=Side.SHORT,
        entry_bar=8,
        entry_price=100.0,
        entry_price_raw=100.0,
        stop_loss=101.0,
        risk_distance=1.0,
        confirmed=True,
    )
    agent = type("A", (), {"symbol": "ETHUSDT", "state_writer": None})()
    life = bind_adopted_lifecycle(trader, agent, side="SHORT")
    assert trader._position.lifecycle_link == "unknown"
    assert life.startswith("unknown:")
    note_dynamic_trail_skip(trader, reason="mark_dynamic_trail", mark_price=99.5, now=2_000_000.0)
    note_hold_trail_fill(
        trader,
        lifecycle_id="previous-long-order",
        order_id=9,
        client_order_id="previous-long-order",
        fill_qty=1.0,
        avg_price=101.0,
        attribution_source="strategy_exit",
    )
    rows = _rows(tmp_path)
    assert [row["kind"] for row in rows] == ["skip"]
    assert rows[0]["lifecycle_link"] == "unknown"
    assert rows[0]["side"] == "SHORT"


def test_long_then_short_exits_stay_on_their_own_lifecycles(tmp_path):
    trader = _trader()
    trader._state_dir = tmp_path
    trader._position = OpenPosition(
        side=Side.LONG,
        entry_bar=1,
        entry_price=100.0,
        entry_price_raw=100.0,
        stop_loss=99.0,
        risk_distance=1.0,
        confirmed=True,
    )
    trader._position.position_lifecycle_id = "life-long"
    note_dynamic_trail_skip(trader, reason="mark_dynamic_trail", mark_price=101.0, now=1_000_000.0)
    note_hold_trail_exit(trader, exit_reason="CLOSE_STOP", pnl_r=-0.1, lifecycle_id="life-long")
    short = OpenPosition(
        side=Side.SHORT,
        entry_bar=20,
        entry_price=100.0,
        entry_price_raw=100.0,
        stop_loss=101.0,
        risk_distance=1.0,
        confirmed=True,
    )
    short.position_lifecycle_id = "life-short"
    trader._position = short
    note_hold_trail_exit(trader, exit_reason="CLOSE_STOP", pnl_r=0.2, lifecycle_id="life-short")
    rows = _rows(tmp_path)
    assert [row["side"] for row in rows] == ["LONG", "LONG"]
    assert all(row["position_lifecycle_id"] == "life-long" for row in rows)


def _receipt(status: str, *, coid: str, qty: float, avg: float, order_id: int = 41):
    return ExitSend(
        "SENT",
        result=OrderResult(
            order_id=order_id,
            symbol="ETHUSDT",
            side="SELL",
            status=status,
            avg_price=avg,
            quantity=qty,
            executed_qty=qty,
            client_order_id=coid,
        ),
        side="LONG",
        coid=coid,
    )


def test_zero_missing_and_nonfinite_prices_are_not_verified(tmp_path):
    _arm_audit(tmp_path)
    for avg in (0.0, None, float("nan"), float("inf")):
        trader = _trader()
        _long(trader, tmp_path)
        exit_auditor.record_exit(
            "ETH", "LONG", pnl_r=-0.2, exit_reason="CLOSE_STOP", source="live",
            verified=False, position_lifecycle_id="life-long", entry_price=100.0, risk_distance=1.0,
        )
        sent = _receipt("FILLED", coid="C-price", qty=1.0, avg=0.0 if avg is None else avg)
        if avg is None:
            sent.result.avg_price = None
        _close_agent(tmp_path, trader, sent)
        kinds = [row["kind"] for row in _rows(tmp_path)]
        assert "verified" not in kinds
        assert "fill" not in kinds
        assert "PRICE_UNVERIFIED" in kinds
        (tmp_path / "aligned_hold_trail_skip.jsonl").unlink()


def test_receipt_for_a_different_order_is_not_this_exit(tmp_path):
    _arm_audit(tmp_path)
    trader = _trader()
    _long(trader, tmp_path)
    exit_auditor.record_exit(
        "ETH", "LONG", pnl_r=-0.2, exit_reason="CLOSE_STOP", source="live",
        verified=False, position_lifecycle_id="life-long", entry_price=100.0, risk_distance=1.0,
    )
    sent = _receipt("FILLED", coid="C-request", qty=1.0, avg=101.0)
    sent.result.client_order_id = "SOME-OTHER-ORDER"
    _close_agent(tmp_path, trader, sent)
    kinds = [row["kind"] for row in _rows(tmp_path)]
    assert "fill" not in kinds
    assert "verified" not in kinds
    assert "ORDER_MISMATCH" in kinds
    assert exit_auditor.records == []


def test_partial_fill_does_not_claim_the_flat_remainder(tmp_path):
    _arm_audit(tmp_path)
    trader = _trader()
    _long(trader, tmp_path, qty=1.0)
    exit_auditor.record_exit(
        "ETH", "LONG", pnl_r=-0.2, exit_reason="CLOSE_STOP", source="live",
        verified=False, position_lifecycle_id="life-long", entry_price=100.0, risk_distance=1.0,
    )
    _close_agent(tmp_path, trader, _receipt("PARTIALLY_FILLED", coid="C-part", qty=0.4, avg=101.0))
    note_hold_trail_fill(
        trader,
        lifecycle_id="life-long",
        order_id=77,
        client_order_id="protective-stop",
        fill_qty=0.6,
        avg_price=99.0,
        attribution_source="exchange_protective",
        fill_scope="partial",
        remainder_attribution="",
    )
    rows = _rows(tmp_path)
    fills = [row for row in rows if row["kind"] == "fill"]
    assert len(fills) == 2
    assert fills[0]["fill_qty"] == pytest.approx(0.4)
    assert fills[0]["fill_scope"] == "partial"
    assert fills[0]["attribution_source"] == "strategy_exit"
    assert fills[1]["attribution_source"] == "exchange_protective"
    assert fills[1]["fill_qty"] == pytest.approx(0.6)
    assert "verified" not in [row["kind"] for row in rows]
    assert any(row["kind"] == "REMAINDER_UNKNOWN" for row in rows)
    assert exit_auditor.records == []


def test_old_lifecycle_fill_does_not_verify_the_new_one(tmp_path):
    _arm_audit(tmp_path)
    exit_auditor._pending.clear()
    exit_auditor.records.clear()
    exit_auditor.record_exit(
        "ETH", "LONG", pnl_r=-0.2, exit_reason="CLOSE_STOP", source="live", verified=False,
        position_lifecycle_id="life-old", exit_request_id="C-old", entry_price=100.0, risk_distance=1.0,
        position_qty=1.0,
    )
    exit_auditor.record_exit(
        "ETH", "SHORT", pnl_r=0.1, exit_reason="CLOSE_STOP", source="live", verified=False,
        position_lifecycle_id="life-new", exit_request_id="C-new", entry_price=100.0, risk_distance=1.0,
    )
    confirmed = exit_auditor.confirm_exit(
        "ETH",
        exit_price=101.0,
        pnl_r=-0.2,
        position_lifecycle_id="life-old",
        exit_request_id="C-old",
        entry_price=100.0,
        risk_distance=1.0,
        side="LONG",
        fill_qty=1.0,
        order_id=91001,
        symbol="ETHUSDT",
        client_order_id="",
    )
    assert confirmed is not None
    assert confirmed.realized_r == pytest.approx(1.0)
    assert confirmed.strategy_estimated_r == pytest.approx(-0.2)
    assert confirmed.net_r is None
    assert confirmed.pnl_r == pytest.approx(1.0)
    assert exit_auditor.confirm_exit("ETH", exit_price=101.0, pnl_r=-0.2) is None
    assert "life-new|C-new" in exit_auditor._pending


def test_estimated_loss_and_profitable_fill_stay_separate(tmp_path):
    _arm_audit(tmp_path)
    trader = _trader()
    _long(trader, tmp_path, qty=1.0)
    exit_auditor.record_exit(
        "ETH", "LONG", pnl_r=-0.2, exit_reason="CLOSE_STOP", source="live", verified=False,
        position_lifecycle_id="life-long", exit_request_id="ex-default", entry_price=100.0,
        risk_distance=1.0, position_qty=1.0,
    )
    _close_agent(tmp_path, trader, _receipt("FILLED", coid="C-win", qty=1.0, avg=101.0))
    verified = [row for row in _rows(tmp_path) if row["kind"] == "verified"]
    assert len(verified) == 1
    assert verified[0]["realized_r"] == pytest.approx(1.0)
    assert verified[0]["strategy_estimated_r"] == pytest.approx(-0.2)
    assert verified[0]["net_r"] is None
    assert verified[0]["pnl_r"] == pytest.approx(1.0)
    assert exit_auditor.records[-1].pnl_r == pytest.approx(1.0)
    assert exit_auditor.records[-1].realized_r == pytest.approx(1.0)


def test_stale_guard_publishes_a_new_snapshot_id():
    DirectionalGuardManager.reset()
    mgr = DirectionalGuardManager.get()
    mgr.replace_snapshot(GuardSnapshot(guard_state="OFF", blocked_side="", block_reason="", mr_lean="NONE"))
    off_1 = mgr.read_published_decision()
    mgr.note_window(GuardEvidence(fresh=False, n_valid=0), bar_ts_ms=1_000)
    stale = mgr.read_published_decision()
    again = mgr.note_window(GuardEvidence(fresh=False, n_valid=0), bar_ts_ms=1_000)
    same = mgr.read_published_decision()
    mgr.note_window(GuardEvidence(fresh=False, n_valid=0), bar_ts_ms=2_000)
    stale_2 = mgr.read_published_decision()
    mgr.replace_snapshot(GuardSnapshot(guard_state="OFF", blocked_side="", block_reason="", mr_lean="NONE"))
    off_2 = mgr.read_published_decision()
    assert off_1["guard_state"] == "OFF"
    assert stale["guard_state"] == "STALE"
    assert stale["guard_snapshot_id"] != off_1["guard_snapshot_id"]
    assert same["guard_snapshot_id"] == stale["guard_snapshot_id"]
    assert again.guard_state == "STALE"
    assert stale_2["guard_snapshot_id"] not in {off_1["guard_snapshot_id"], stale["guard_snapshot_id"]}
    assert off_2["guard_snapshot_id"] not in {
        off_1["guard_snapshot_id"], stale["guard_snapshot_id"], stale_2["guard_snapshot_id"],
    }
    DirectionalGuardManager.reset()
    other = DirectionalGuardManager.get()
    other.replace_snapshot(GuardSnapshot(guard_state="OFF", blocked_side="", block_reason=""))
    assert other.read_published_decision()["run_id"] != off_1["run_id"]
    assert other.read_published_decision()["guard_snapshot_id"] != off_1["guard_snapshot_id"]


def test_adopt_ignores_a_historical_same_side_open(tmp_path):
    trader = _trader()
    trader._state_dir = tmp_path
    trader._position = OpenPosition(
        side=Side.LONG,
        entry_bar=3,
        entry_price=100.0,
        entry_price_raw=100.0,
        stop_loss=99.0,
        risk_distance=1.0,
        confirmed=True,
    )
    state = type("S", (), {})()
    state.execution_events = [{
        "symbol": "ETHUSDT",
        "event": "ORDER_FILLED",
        "reason": "market_open",
        "side": "LONG",
        "client_order_id": "historical-long",
        "position_lifecycle_id": "historical-long",
    }]
    writer = type("W", (), {"_state": state})()
    agent = type("A", (), {"symbol": "ETHUSDT", "state_writer": writer})()
    life = bind_adopted_lifecycle(trader, agent, side="LONG")
    assert trader._position.lifecycle_link == "unknown"
    assert life.startswith("unknown:")
    assert "historical-long" not in life


def test_real_trader_close_keeps_position_facts_after_the_position_is_cleared(tmp_path):
    _arm_audit(tmp_path)
    trader = _trader()
    trader.audit_source = "live"
    trader._state_dir = tmp_path
    trader._position = OpenPosition(
        side=Side.LONG,
        entry_bar=1,
        entry_price=100.0,
        entry_price_raw=100.0,
        stop_loss=99.0,
        risk_distance=1.0,
        best_r=0.4,
        position_qty=1.0,
        confirmed=True,
    )
    trader._position.position_lifecycle_id = "life-long"
    note_dynamic_trail_skip(trader, reason="mark_dynamic_trail", mark_price=100.4, now=1_000_000.0)
    evt = trader._close_event(
        Bar(timestamp="t", open=100.0, high=101.0, low=99.0, close=101.0, volume=1.0),
        EventType.CLOSE_STOP,
        99.8,
        -0.2,
        3,
    )
    assert trader._position is None
    assert evt is not None
    assert float(evt.position_qty) == pytest.approx(1.0)
    assert evt.position_lifecycle_id == "life-long"
    parked = exit_auditor._pending.get(f"life-long|{evt.audit_exit_request_id}")
    assert parked is not None
    assert parked.entry_price == pytest.approx(100.0)
    assert parked.risk_distance == pytest.approx(1.0)
    assert parked.position_qty == pytest.approx(1.0)
    _close_agent(tmp_path, trader, _receipt("FILLED", coid="C-real", qty=1.0, avg=101.0), evt)
    verified = [row for row in _rows(tmp_path) if row["kind"] == "verified"]
    assert len(verified) == 1
    assert verified[0]["realized_r"] == pytest.approx(1.0)
    assert verified[0]["strategy_estimated_r"] == pytest.approx(-0.2)
    assert verified[0]["net_r"] is None
    assert exit_auditor.records[-1].entry_price == pytest.approx(100.0)
    assert exit_auditor.records[-1].position_qty == pytest.approx(1.0)
    assert exit_auditor.records[-1].realized_r == pytest.approx(1.0)


def test_overfill_is_not_a_verified_close(tmp_path):
    _arm_audit(tmp_path)
    trader = _trader()
    _long(trader, tmp_path, qty=1.0)
    exit_auditor.record_exit(
        "ETH", "LONG", pnl_r=-0.2, exit_reason="CLOSE_STOP", source="live", verified=False,
        position_lifecycle_id="life-long", entry_price=100.0, risk_distance=1.0, position_qty=1.0,
    )
    _close_agent(tmp_path, trader, _receipt("FILLED", coid="C-over", qty=1.5, avg=101.0))
    kinds = [row["kind"] for row in _rows(tmp_path)]
    assert "verified" not in kinds
    assert "OVERFILL" in kinds
    fills = [row for row in _rows(tmp_path) if row["kind"] == "fill"]
    assert len(fills) == 1
    assert fills[0]["fill_scope"] == "overfill"
    assert fills[0]["fill_qty"] == pytest.approx(1.5)
    assert exit_auditor.records == []


def test_voiding_an_old_exit_request_leaves_the_new_one(tmp_path):
    _arm_audit(tmp_path)
    exit_auditor.record_exit(
        "ETH", "LONG", pnl_r=-0.2, exit_reason="CLOSE_STOP", source="live", verified=False,
        position_lifecycle_id="life-long", exit_request_id="C-old",
        entry_price=100.0, risk_distance=1.0, position_qty=1.0,
    )
    exit_auditor.record_exit(
        "ETH", "LONG", pnl_r=0.4, exit_reason="CLOSE_TRAIL", source="live", verified=False,
        position_lifecycle_id="life-long", exit_request_id="C-new",
        entry_price=100.0, risk_distance=1.0, position_qty=1.0,
    )
    exit_auditor.record_exit(
        "ETH", "SHORT", pnl_r=-0.1, exit_reason="CLOSE_STOP", source="live", verified=False,
        position_lifecycle_id="life-next", exit_request_id="C-next", entry_price=90.0,
        risk_distance=1.0, position_qty=2.0,
    )
    voided = exit_auditor.void_exit(
        "ETH",
        reason="stale",
        position_lifecycle_id="life-long",
        exit_request_id="C-old",
    )
    assert voided is not None
    assert voided.exit_request_id == "C-old"
    assert "life-long|C-old" not in exit_auditor._pending
    assert "life-long|C-new" in exit_auditor._pending
    assert exit_auditor._pending["life-long|C-new"].strategy_estimated_r == pytest.approx(0.4)
    assert "life-next|C-next" in exit_auditor._pending
    exit_auditor.void_exit("ETH", reason="no-request", position_lifecycle_id="life-long")
    assert "life-long|C-new" in exit_auditor._pending


def _event(reason: EventType, request_id: str, *, life: str, qty: float, close: float, pnl: float) -> TradeEvent:
    evt = TradeEvent(
        event=reason,
        coin="ETH",
        timestamp="t",
        bar_index=2,
        side=Side.LONG,
        entry_price=100.0,
        close_price=close,
        stop_loss=99.0,
        risk_distance=1.0,
        pnl_r=pnl,
    )
    setattr(evt, "audit_exit_request_id", request_id)
    setattr(evt, "position_lifecycle_id", life)
    setattr(evt, "position_qty", qty)
    return evt


def test_remaining_twenty_percent_profit_is_not_a_full_position(tmp_path):
    _arm_audit(tmp_path)
    trader = _trader()
    trader.audit_source = "live"
    trader._state_dir = tmp_path
    trader._position = OpenPosition(
        side=Side.LONG, entry_bar=1, entry_price=100.0, entry_price_raw=100.0,
        stop_loss=99.0, risk_distance=1.0, best_r=1.0, position_qty=0.2, confirmed=True,
    )
    trader._position.position_lifecycle_id = "life-long"
    trader._position.remaining_ratio = 0.2
    note_dynamic_trail_skip(trader, reason="mark_dynamic_trail", mark_price=101.0, now=1_000_000.0)
    evt = trader._close_event(
        Bar(timestamp="t", open=100.0, high=101.0, low=99.0, close=101.0, volume=1.0),
        EventType.CLOSE_STOP, 101.0, 1.0, 4,
    )
    assert evt.pnl_r == pytest.approx(0.2)
    learned: list = []
    _close_agent(tmp_path, trader, _receipt("FILLED", coid="C-rem", qty=0.2, avg=101.0), evt, learned)
    rec = exit_auditor.records[-1]
    assert rec.price_move_r == pytest.approx(1.0)
    assert rec.realized_r == pytest.approx(0.2)
    assert rec.lifecycle_realized_r == pytest.approx(0.2)
    assert rec.net_r is None
    assert rec.strategy_estimated_r == pytest.approx(0.2)
    assert learned[-1]["pnl_r"] == pytest.approx(0.2)


def test_remaining_twenty_percent_loss_stays_a_fifth(tmp_path):
    _arm_audit(tmp_path)
    trader = _trader()
    trader.audit_source = "live"
    trader._state_dir = tmp_path
    trader._position = OpenPosition(
        side=Side.LONG, entry_bar=1, entry_price=100.0, entry_price_raw=100.0,
        stop_loss=99.0, risk_distance=1.0, position_qty=0.2, confirmed=True,
    )
    trader._position.position_lifecycle_id = "life-long"
    trader._position.remaining_ratio = 0.2
    note_dynamic_trail_skip(trader, reason="mark_dynamic_trail", mark_price=99.0, now=1_000_000.0)
    evt = trader._close_event(
        Bar(timestamp="t", open=100.0, high=101.0, low=99.0, close=99.0, volume=1.0),
        EventType.CLOSE_STOP, 99.0, -1.0, 4,
    )
    learned: list = []
    _close_agent(tmp_path, trader, _receipt("FILLED", coid="C-loss", qty=0.2, avg=99.0), evt, learned)
    rec = exit_auditor.records[-1]
    assert rec.price_move_r == pytest.approx(-1.0)
    assert rec.realized_r == pytest.approx(-0.2)
    assert rec.net_r is None
    assert learned[-1]["pnl_r"] == pytest.approx(-0.2)


def test_split_fills_do_not_book_the_remainder_twice(tmp_path):
    _arm_audit(tmp_path)
    for req, qty in (("slice-a", 0.1), ("slice-b", 0.1)):
        exit_auditor.record_exit(
            "ETH", "LONG", pnl_r=0.1, exit_reason="CLOSE_STOP", source="live", verified=False,
            position_lifecycle_id="life-long", exit_request_id=req, entry_price=100.0,
            risk_distance=1.0, position_qty=qty, initial_qty=1.0,
        )
        exit_auditor.attach_exchange_order("life-long", req, f"C-{req}")
    first = exit_auditor.confirm_exit(
        "ETH", exit_price=101.0, position_lifecycle_id="life-long", exit_request_id="slice-a",
        fill_qty=0.1, client_order_id="C-slice-a", side="LONG",
        order_id=91011, fill_id="slice-a", symbol="ETHUSDT",
    )
    second = exit_auditor.confirm_exit(
        "ETH", exit_price=101.0, position_lifecycle_id="life-long", exit_request_id="slice-b",
        fill_qty=0.1, client_order_id="C-slice-b", side="LONG",
        order_id=91012, fill_id="slice-b", symbol="ETHUSDT",
    )
    assert first.realized_r == pytest.approx(0.1)
    assert first.lifecycle_realized_r == pytest.approx(0.1)
    assert second.realized_r == pytest.approx(0.1)
    assert second.lifecycle_realized_r == pytest.approx(0.2)
    assert second.price_move_r == pytest.approx(1.0)


def test_old_exit_request_returning_first_does_not_verify_the_newer_one(tmp_path):
    _arm_audit(tmp_path)
    trader = _trader()
    _long(trader, tmp_path, qty=1.0)
    exit_auditor.record_exit(
        "ETH", "LONG", pnl_r=-0.2, exit_reason="CLOSE_STOP", source="live", verified=False,
        position_lifecycle_id="life-long", exit_request_id="ex-stop", entry_price=100.0,
        risk_distance=1.0, position_qty=1.0,
    )
    exit_auditor.record_exit(
        "ETH", "LONG", pnl_r=0.4, exit_reason="CLOSE_TRAIL", source="live", verified=False,
        position_lifecycle_id="life-long", exit_request_id="ex-trail", entry_price=100.0,
        risk_distance=1.0, position_qty=1.0,
    )
    evt = _event(EventType.CLOSE_STOP, "ex-stop", life="life-long", qty=1.0, close=101.0, pnl=-0.2)
    _close_agent(tmp_path, trader, _receipt("FILLED", coid="C-old", qty=1.0, avg=101.0), evt)
    assert exit_auditor.records[-1].exit_reason == "CLOSE_STOP"
    assert exit_auditor.records[-1].realized_r == pytest.approx(1.0)
    assert "life-long|ex-trail" in exit_auditor._pending
    assert exit_auditor._pending["life-long|ex-trail"].exit_reason == "CLOSE_TRAIL"


def test_new_exit_request_returning_first_leaves_the_old_one(tmp_path):
    _arm_audit(tmp_path)
    trader = _trader()
    _long(trader, tmp_path, qty=1.0)
    exit_auditor.record_exit(
        "ETH", "LONG", pnl_r=-0.2, exit_reason="CLOSE_STOP", source="live", verified=False,
        position_lifecycle_id="life-long", exit_request_id="ex-stop", entry_price=100.0,
        risk_distance=1.0, position_qty=1.0,
    )
    exit_auditor.record_exit(
        "ETH", "LONG", pnl_r=0.4, exit_reason="CLOSE_TRAIL", source="live", verified=False,
        position_lifecycle_id="life-long", exit_request_id="ex-trail", entry_price=100.0,
        risk_distance=1.0, position_qty=1.0,
    )
    evt = _event(EventType.CLOSE_TRAIL, "ex-trail", life="life-long", qty=1.0, close=101.0, pnl=0.4)
    _close_agent(tmp_path, trader, _receipt("FILLED", coid="C-new", qty=1.0, avg=101.0), evt)
    assert exit_auditor.records[-1].exit_reason == "CLOSE_TRAIL"
    assert "life-long|ex-stop" in exit_auditor._pending


def test_old_lifecycle_receipt_ignores_the_position_now_in_memory(tmp_path):
    _arm_audit(tmp_path)
    trader = _trader()
    trader._state_dir = tmp_path
    trader._position = OpenPosition(
        side=Side.LONG, entry_bar=9, entry_price=50.0, entry_price_raw=50.0,
        stop_loss=49.0, risk_distance=1.0, position_qty=1.0, confirmed=True,
    )
    trader._position.position_lifecycle_id = "life-new"
    note_dynamic_trail_skip(trader, reason="mark_dynamic_trail", mark_price=100.4, now=1_000_000.0)
    trader._position.position_lifecycle_id = "life-old"
    note_dynamic_trail_skip(trader, reason="mark_dynamic_trail", mark_price=100.4, now=1_000_010.0)
    trader._position.position_lifecycle_id = "life-new"
    exit_auditor.record_exit(
        "ETH", "LONG", pnl_r=0.2, exit_reason="CLOSE_STOP", source="live", verified=False,
        position_lifecycle_id="life-old", exit_request_id="ex-old", entry_price=100.0,
        risk_distance=1.0, position_qty=0.2, initial_qty=1.0, remaining_ratio=0.2,
    )
    exit_auditor.record_exit(
        "ETH", "LONG", pnl_r=0.1, exit_reason="NEW_EXIT", source="live", verified=False,
        position_lifecycle_id="life-new", exit_request_id="ex-new", entry_price=50.0,
        risk_distance=1.0, position_qty=1.0,
    )
    evt = _event(EventType.CLOSE_STOP, "ex-old", life="life-old", qty=0.2, close=101.0, pnl=0.2)
    _close_agent(tmp_path, trader, _receipt("FILLED", coid="C-old-life", qty=0.2, avg=101.0), evt)
    assert exit_auditor.records[-1].position_lifecycle_id == "life-old"
    assert exit_auditor.records[-1].exit_reason == "CLOSE_STOP"
    assert exit_auditor.records[-1].realized_r == pytest.approx(0.2)
    assert "life-new|ex-new" in exit_auditor._pending
    assert exit_auditor._pending["life-new|ex-new"].exit_reason == "NEW_EXIT"


def test_unknown_quantity_is_not_recorded_as_a_partial_fill(tmp_path):
    _arm_audit(tmp_path)
    trader = _trader()
    _long(trader, tmp_path, qty=0.0)
    trader._position.position_qty = 0.0
    exit_auditor.record_exit(
        "ETH", "LONG", pnl_r=-0.2, exit_reason="CLOSE_STOP", source="live", verified=False,
        position_lifecycle_id="life-long", exit_request_id="ex-default", entry_price=100.0,
        risk_distance=1.0, position_qty=0.0,
    )
    _close_agent(tmp_path, trader, _receipt("FILLED", coid="C-unknown", qty=1.0, avg=101.0))
    kinds = [row["kind"] for row in _rows(tmp_path)]
    assert "QUANTITY_UNKNOWN" in kinds
    assert "verified" not in kinds
    assert "fill" not in kinds
    assert "REMAINDER_UNKNOWN" not in kinds
    assert exit_auditor.records == []


def _slice(req: str, qty: float):
    exit_auditor.record_exit(
        "ETH", "LONG", pnl_r=qty, exit_reason="CLOSE_STOP", source="live", verified=False,
        position_lifecycle_id="life-long", exit_request_id=req, entry_price=100.0,
        risk_distance=1.0, position_qty=qty, initial_qty=1.0,
    )
    exit_auditor.attach_exchange_order("life-long", req, f"C-{req}")


def _confirm_slice(req: str, qty: float, *, order_id: int, fill_id: str = ""):
    return exit_auditor.confirm_exit(
        "ETH", exit_price=101.0, position_lifecycle_id="life-long", exit_request_id=req,
        fill_qty=qty, client_order_id=f"C-{req}", side="LONG",
        order_id=order_id, fill_id=fill_id, account="acct", symbol="ETHUSDT",
    )


def test_the_same_exchange_fill_cannot_be_claimed_by_two_requests(tmp_path):
    _arm_audit(tmp_path)
    _slice("req-a", 0.1)
    _slice("req-b", 0.1)
    first = _confirm_slice("req-a", 0.1, order_id=41)
    again = _confirm_slice("req-a", 0.1, order_id=41)
    second = _confirm_slice("req-b", 0.1, order_id=41)
    assert first.realized_r == pytest.approx(0.1)
    assert first.lifecycle_realized_r == pytest.approx(0.1)
    assert again is None
    assert second is None
    assert exit_auditor._lifecycle_realized["life-long"] == pytest.approx(0.1)


def test_two_fill_ids_on_one_order_both_count(tmp_path):
    _arm_audit(tmp_path)
    _slice("req-a", 0.1)
    _slice("req-b", 0.1)
    first = _confirm_slice("req-a", 0.1, order_id=41, fill_id="t1")
    second = _confirm_slice("req-b", 0.1, order_id=41, fill_id="t2")
    assert first.realized_r == pytest.approx(0.1)
    assert second.realized_r == pytest.approx(0.1)
    assert second.lifecycle_realized_r == pytest.approx(0.2)


def test_cumulative_fill_report_books_only_the_new_quantity(tmp_path):
    _arm_audit(tmp_path)
    _slice("req-a", 0.1)
    _slice("req-b", 0.2)
    first = _confirm_slice("req-a", 0.1, order_id=41)
    second = _confirm_slice("req-b", 0.2, order_id=41)
    assert first.realized_r == pytest.approx(0.1)
    assert second.realized_r == pytest.approx(0.1)
    assert second.lifecycle_realized_r == pytest.approx(0.2)
    assert exit_auditor._order_cum["acct|ETHUSDT|41"] == pytest.approx(0.2)


def test_restart_rejects_a_fill_that_was_already_booked(tmp_path):
    _arm_audit(tmp_path)
    _slice("req-a", 0.1)
    _slice("req-b", 0.1)
    assert _confirm_slice("req-a", 0.1, order_id=77).realized_r == pytest.approx(0.1)
    exit_auditor._booked_qty = {}
    exit_auditor._lifecycle_realized = {}
    exit_auditor._fills = {}
    exit_auditor._order_cum = {}
    exit_auditor._ledger_path_loaded = ""
    assert _confirm_slice("req-b", 0.1, order_id=77) is None
    assert exit_auditor._lifecycle_realized["life-long"] == pytest.approx(0.1)


def test_harvest_reduce_and_the_remainder_make_one_complete_lifecycle(tmp_path):
    _arm_audit(tmp_path)
    trader = _trader()
    trader.audit_source = "live"
    trader._state_dir = tmp_path
    exit_auditor.record_exit(
        "ETH", "LONG", pnl_r=0.8, exit_reason="CLOSE_MAX_RR", source="live", verified=False,
        position_lifecycle_id="life-long", exit_request_id="ex-harvest", entry_price=100.0,
        risk_distance=1.0, position_qty=0.8, initial_qty=1.0,
    )
    evt = TradeEvent(
        event=EventType.CLOSE_MAX_RR, coin="ETH", timestamp="t", bar_index=3,
        side=Side.LONG, entry_price=100.0, close_price=101.0, stop_loss=100.0,
        risk_distance=1.0, pnl_r=0.8, close_ratio=0.8,
    )
    setattr(evt, "audit_exit_request_id", "ex-harvest")
    setattr(evt, "position_lifecycle_id", "life-long")
    agent = _close_agent(
        tmp_path, trader,
        _receipt("FILLED", coid="C-harvest", qty=0.8, avg=101.0, order_id=80),
        evt,
        execute=False,
    )

    agent._protective_snapshot_or_none = lambda *_a, **_k: _done(None)
    agent._cleanup_residual_protective_orders = lambda *_a, **_k: _done(None)
    agent.client.get_position = lambda *_a, **_k: _done({"positionAmt": 0})
    asyncio.run(agent._handle_harvest_reduce(evt))
    harvested = exit_auditor.records[-1]
    assert harvested.exit_reason == "CLOSE_MAX_RR"
    assert harvested.realized_r == pytest.approx(0.8)
    assert harvested.lifecycle_cumulative_complete is False
    _slice("ex-rest", 0.2)
    rest = _confirm_slice("ex-rest", 0.2, order_id=81, fill_id="rest")
    assert rest.realized_r == pytest.approx(0.2)
    assert rest.lifecycle_realized_r == pytest.approx(1.0)
    assert rest.lifecycle_cumulative_complete is True


def _done(value):
    async def _inner(*_a, **_k):
        return value
    return _inner()


def test_identity_unknown_is_not_an_active_strategy_exit(tmp_path, monkeypatch):
    _arm_audit(tmp_path)
    trader = _trader()
    _long(trader, tmp_path, qty=1.0)
    captured = []

    def _capture(**kwargs):
        captured.append(kwargs)
        return {}

    monkeypatch.setattr("engine.position_continuity.shadow.record_exit_execution", _capture)
    evt = _event(EventType.CLOSE_STOP, "ex-missing", life="life-long", qty=1.0, close=101.0, pnl=-0.2)
    _close_agent(tmp_path, trader, _receipt("FILLED", coid="C-stray", qty=1.0, avg=101.0), evt)
    kinds = [row["kind"] for row in _rows(tmp_path)]
    assert "IDENTITY_UNKNOWN" in kinds
    assert "verified" not in kinds
    assert exit_auditor.records == []
    assert captured
    assert captured[-1]["status"] == "EXCHANGE_FILL_UNATTRIBUTED"
    assert captured[-1]["execution_source"] == "UNKNOWN"


def _open_request(req: str, qty: float, *, initial: float = 1.0):
    exit_auditor.record_exit(
        "ETH", "LONG", pnl_r=qty, exit_reason="CLOSE_STOP", source="live", verified=False,
        position_lifecycle_id="life-long", exit_request_id=req, entry_price=100.0,
        risk_distance=1.0, position_qty=qty, initial_qty=initial,
    )


def _run_again(agent, sent: ExitSend, evt: TradeEvent):
    async def _sent(*_a, **_k):
        return sent

    agent._guarded_close = _sent
    asyncio.run(agent._handle_close(evt))


def test_agent_close_passes_the_order_into_the_fill_ledger(tmp_path):
    _arm_audit(tmp_path)
    trader = _trader()
    _long(trader, tmp_path, qty=0.2)
    _open_request("ex-a", 0.2)
    _open_request("ex-b", 0.2)
    first = _event(EventType.CLOSE_STOP, "ex-a", life="life-long", qty=0.2, close=101.0, pnl=0.2)
    agent = _close_agent(
        tmp_path, trader, _receipt("FILLED", coid="C-a", qty=0.2, avg=101.0, order_id=41), first,
    )
    assert exit_auditor.records[-1].realized_r == pytest.approx(0.2)
    assert exit_auditor._lifecycle_realized["life-long"] == pytest.approx(0.2)
    second = _event(EventType.CLOSE_STOP, "ex-b", life="life-long", qty=0.2, close=101.0, pnl=0.2)
    _run_again(agent, _receipt("FILLED", coid="C-b", qty=0.2, avg=101.0, order_id=41), second)
    assert len(exit_auditor.records) == 1
    assert exit_auditor._lifecycle_realized["life-long"] == pytest.approx(0.2)


def test_agent_cumulative_average_prices_only_the_new_quantity(tmp_path):
    _arm_audit(tmp_path)
    trader = _trader()
    _long(trader, tmp_path, qty=1.0)
    _open_request("ex-part", 1.0)
    first = _event(EventType.CLOSE_STOP, "ex-part", life="life-long", qty=1.0, close=101.0, pnl=0.1)
    agent = _close_agent(
        tmp_path, trader,
        _receipt("PARTIALLY_FILLED", coid="C-part", qty=0.1, avg=101.0, order_id=41),
        first,
    )
    assert exit_auditor.records[-1].realized_r == pytest.approx(0.1)
    second = _event(EventType.CLOSE_STOP, "ex-part", life="life-long", qty=1.0, close=102.0, pnl=0.2)
    _run_again(
        agent,
        _receipt("PARTIALLY_FILLED", coid="C-part", qty=0.2, avg=102.0, order_id=41),
        second,
    )
    assert exit_auditor.records[-1].exit_price == pytest.approx(103.0)
    assert exit_auditor.records[-1].realized_r == pytest.approx(0.3)
    assert exit_auditor.records[-1].lifecycle_realized_r == pytest.approx(0.4)
    assert "life-long|ex-part" in exit_auditor._pending


def test_agent_same_request_accepts_two_fill_ids(tmp_path):
    _arm_audit(tmp_path)
    trader = _trader()
    _long(trader, tmp_path, qty=1.0)
    _open_request("ex-part", 1.0)
    first_receipt = _receipt("PARTIALLY_FILLED", coid="C-part", qty=0.1, avg=101.0, order_id=41)
    setattr(first_receipt.result, "fill_id", "t1")
    first = _event(EventType.CLOSE_STOP, "ex-part", life="life-long", qty=1.0, close=101.0, pnl=0.1)
    agent = _close_agent(tmp_path, trader, first_receipt, first)
    second_receipt = _receipt("PARTIALLY_FILLED", coid="C-part", qty=0.1, avg=101.0, order_id=41)
    setattr(second_receipt.result, "fill_id", "t2")
    second = _event(EventType.CLOSE_STOP, "ex-part", life="life-long", qty=1.0, close=101.0, pnl=0.1)
    _run_again(agent, second_receipt, second)
    assert [row.realized_r for row in exit_auditor.records] == pytest.approx([0.1, 0.1])
    assert exit_auditor.records[-1].lifecycle_realized_r == pytest.approx(0.2)
    assert "life-long|ex-part" in exit_auditor._pending


def test_agent_cumulative_report_then_its_fill_is_not_booked_again(tmp_path):
    _arm_audit(tmp_path)
    trader = _trader()
    _long(trader, tmp_path, qty=1.0)
    _open_request("ex-part", 1.0)
    first = _event(EventType.CLOSE_STOP, "ex-part", life="life-long", qty=1.0, close=102.0, pnl=0.4)
    agent = _close_agent(
        tmp_path, trader,
        _receipt("PARTIALLY_FILLED", coid="C-part", qty=0.2, avg=102.0, order_id=41),
        first,
    )
    assert exit_auditor.records[-1].lifecycle_realized_r == pytest.approx(0.4)
    later = _receipt("PARTIALLY_FILLED", coid="C-part", qty=0.1, avg=101.0, order_id=41)
    setattr(later.result, "fill_id", "t1")
    _run_again(
        agent, later,
        _event(EventType.CLOSE_STOP, "ex-part", life="life-long", qty=1.0, close=101.0, pnl=0.1),
    )
    assert len(exit_auditor.records) == 1
    assert exit_auditor._lifecycle_realized["life-long"] == pytest.approx(0.4)


def test_reset_runtime_ledger_reloads_a_booked_fill(tmp_path):
    _arm_audit(tmp_path)
    trader = _trader()
    _long(trader, tmp_path, qty=0.2)
    _open_request("ex-a", 0.2)
    _open_request("ex-b", 0.2)
    first = _event(EventType.CLOSE_STOP, "ex-a", life="life-long", qty=0.2, close=101.0, pnl=0.2)
    agent = _close_agent(
        tmp_path, trader, _receipt("FILLED", coid="C-a", qty=0.2, avg=101.0, order_id=77), first,
    )
    assert len(exit_auditor.records) == 1
    exit_auditor.reset_runtime_ledger()
    _run_again(
        agent,
        _receipt("FILLED", coid="C-b", qty=0.2, avg=101.0, order_id=77),
        _event(EventType.CLOSE_STOP, "ex-b", life="life-long", qty=0.2, close=101.0, pnl=0.2),
    )
    assert len(exit_auditor.records) == 1
    assert exit_auditor._lifecycle_realized["life-long"] == pytest.approx(0.2)


def test_corrupt_ledger_does_not_publish_and_the_close_still_finishes(tmp_path):
    _arm_audit(tmp_path)
    (tmp_path / "exit_fill_ledger.json").write_text("{not-json", encoding="utf-8")
    exit_auditor._ledger_path_loaded = ""
    trader = _trader()
    _long(trader, tmp_path, qty=1.0)
    _open_request("ex-a", 1.0)
    evt = _event(EventType.CLOSE_STOP, "ex-a", life="life-long", qty=1.0, close=101.0, pnl=1.0)
    agent = _close_agent(
        tmp_path, trader, _receipt("FILLED", coid="C-a", qty=1.0, avg=101.0, order_id=41), evt,
    )
    assert exit_auditor.records == []
    assert agent.state.position_open is False
    assert "life-long|ex-a" in exit_auditor._pending


def test_ledger_write_failure_does_not_publish_a_verified_return(tmp_path, monkeypatch):
    _arm_audit(tmp_path)
    trader = _trader()
    _long(trader, tmp_path, qty=1.0)
    _open_request("ex-a", 1.0)
    monkeypatch.setattr(exit_auditor, "_save_ledger", lambda: False)
    evt = _event(EventType.CLOSE_STOP, "ex-a", life="life-long", qty=1.0, close=101.0, pnl=1.0)
    agent = _close_agent(
        tmp_path, trader, _receipt("FILLED", coid="C-a", qty=1.0, avg=101.0, order_id=41), evt,
    )
    assert exit_auditor.records == []
    assert agent.state.position_open is False
    assert "life-long|ex-a" in exit_auditor._pending
    assert exit_auditor._orders == {}


def test_partial_fill_keeps_the_remainder_and_the_request(tmp_path):
    _arm_audit(tmp_path)
    trader = _trader()
    _long(trader, tmp_path, qty=1.0)
    _open_request("ex-part", 1.0)
    evt = _event(EventType.CLOSE_STOP, "ex-part", life="life-long", qty=1.0, close=101.0, pnl=0.1)
    agent = _close_agent(
        tmp_path, trader,
        _receipt("PARTIALLY_FILLED", coid="C-part", qty=0.1, avg=101.0, order_id=41),
        evt,
        execute=False,
    )
    cancelled = []

    async def _cancel(*_a, **_k):
        cancelled.append("cancel")

    async def _still_open(symbol):
        return {"symbol": symbol, "positionAmt": 0.9}

    agent._cancel_orders = _cancel
    agent.client.get_position = _still_open
    asyncio.run(agent._handle_close(evt))
    assert len(exit_auditor.records) == 1
    assert exit_auditor.records[-1].realized_r == pytest.approx(0.1)
    assert exit_auditor.records[-1].verified is True
    assert "life-long|ex-part" in exit_auditor._pending
    assert trader._position is not None
    assert trader._position.position_qty == pytest.approx(0.9)
    assert agent.state.position_open is True
    assert cancelled == []
    asyncio.run(agent._handle_close(evt))
    assert len(exit_auditor.records) == 1
    assert exit_auditor._lifecycle_realized["life-long"] == pytest.approx(0.1)


def test_harvest_does_not_verify_a_different_client_order(tmp_path):
    _arm_audit(tmp_path)
    trader = _trader()
    trader.audit_source = "live"
    trader._state_dir = tmp_path
    exit_auditor.record_exit(
        "ETH", "LONG", pnl_r=0.8, exit_reason="CLOSE_MAX_RR", source="live", verified=False,
        position_lifecycle_id="life-long", exit_request_id="ex-harvest", entry_price=100.0,
        risk_distance=1.0, position_qty=0.8, initial_qty=1.0,
    )
    evt = TradeEvent(
        event=EventType.CLOSE_MAX_RR, coin="ETH", timestamp="t", bar_index=3,
        side=Side.LONG, entry_price=100.0, close_price=101.0, stop_loss=100.0,
        risk_distance=1.0, pnl_r=0.8, close_ratio=0.8,
    )
    setattr(evt, "audit_exit_request_id", "ex-harvest")
    setattr(evt, "position_lifecycle_id", "life-long")
    sent = _receipt("FILLED", coid="C-harvest", qty=0.8, avg=101.0, order_id=80)
    sent.result.client_order_id = "WRONG"
    learned: list = []
    agent = _close_agent(tmp_path, trader, sent, evt, learned, execute=False)
    agent._protective_snapshot_or_none = lambda *_a, **_k: _done(None)
    agent._cleanup_residual_protective_orders = lambda *_a, **_k: _done(None)
    agent.client.get_position = lambda *_a, **_k: _done({"positionAmt": 0})
    import engine.learning_loop as learning
    previous = learning.learning_loop.on_trade_result

    def _learn(*_a, **k):
        learned.append(k)

    learning.learning_loop.on_trade_result = _learn
    try:
        asyncio.run(agent._handle_harvest_reduce(evt))
    finally:
        learning.learning_loop.on_trade_result = previous
    assert exit_auditor.records == []
    assert learned == []
    assert "life-long|ex-harvest" in exit_auditor._pending
    assert exit_auditor._pending["life-long|ex-harvest"].client_order_id != "WRONG"


def test_out_of_order_cumulative_and_fill_reports_keep_four_tenths(tmp_path):
    _arm_audit(tmp_path)
    trader = _trader()
    _long(trader, tmp_path, qty=1.0)
    _open_request("ex-part", 1.0)
    evt = _event(EventType.CLOSE_STOP, "ex-part", life="life-long", qty=1.0, close=101.0, pnl=0.1)
    first = _receipt("PARTIALLY_FILLED", coid="C-part", qty=0.1, avg=101.0, order_id=41)
    agent = _close_agent(tmp_path, trader, first, evt)
    second = _receipt("PARTIALLY_FILLED", coid="C-part", qty=0.1, avg=103.0, order_id=41)
    setattr(second.result, "fill_id", "t-new")
    _run_again(agent, second, evt)
    third = _receipt("PARTIALLY_FILLED", coid="C-part", qty=0.1, avg=101.0, order_id=41)
    setattr(third.result, "fill_id", "t-old")
    _run_again(agent, third, evt)
    assert exit_auditor._lifecycle_realized["life-long"] == pytest.approx(0.4)
    assert [row.realized_r for row in exit_auditor.records] == pytest.approx([0.1, 0.3])
    booked = len(exit_auditor.records)
    _run_again(agent, first, evt)
    _run_again(agent, second, evt)
    _run_again(agent, third, evt)
    assert len(exit_auditor.records) == booked
    assert exit_auditor._lifecycle_realized["life-long"] == pytest.approx(0.4)
    exit_auditor.reset_runtime_ledger()
    _run_again(agent, first, evt)
    _run_again(agent, second, evt)
    _run_again(agent, third, evt)
    assert len(exit_auditor.records) == booked
    assert exit_auditor._lifecycle_realized["life-long"] == pytest.approx(0.4)


def test_fills_before_the_cumulative_report_also_total_four_tenths(tmp_path):
    _arm_audit(tmp_path)
    trader = _trader()
    _long(trader, tmp_path, qty=1.0)
    _open_request("ex-part", 1.0)
    evt = _event(EventType.CLOSE_STOP, "ex-part", life="life-long", qty=1.0, close=101.0, pnl=0.1)
    older = _receipt("PARTIALLY_FILLED", coid="C-part", qty=0.1, avg=101.0, order_id=55)
    setattr(older.result, "fill_id", "t-old")
    agent = _close_agent(tmp_path, trader, older, evt)
    newer = _receipt("PARTIALLY_FILLED", coid="C-part", qty=0.1, avg=103.0, order_id=55)
    setattr(newer.result, "fill_id", "t-new")
    _run_again(agent, newer, evt)
    cumulative = _receipt("PARTIALLY_FILLED", coid="C-part", qty=0.2, avg=102.0, order_id=55)
    _run_again(agent, cumulative, evt)
    assert exit_auditor._lifecycle_realized["life-long"] == pytest.approx(0.4)
    exit_auditor.reset_runtime_ledger()
    _run_again(agent, older, evt)
    _run_again(agent, newer, evt)
    _run_again(agent, cumulative, evt)
    assert exit_auditor._lifecycle_realized["life-long"] == pytest.approx(0.4)
