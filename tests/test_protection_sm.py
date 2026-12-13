"""Protection state machine: a stop missing from the open books is a question, not a verdict."""
from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace

import pytest

from engine.live import protection_sm as sm
from exchange.binance_client import BinanceApiError

SYM = "ENAUSDT"


def writer(positions=None, book="AUTHORITATIVE"):
    st = SimpleNamespace(positions_book_status=book, exchange_positions=dict(positions or {}), agents={})
    return SimpleNamespace(_state=st)


def pos(side="SHORT", qty=100.0, mark=0.2):
    return {"symbol": SYM, "side": side, "quantity": qty, "mark_price": mark, "entry_price": mark}


def algo(side="SHORT", trigger=0.21, qty=100.0, algo_id=11, typ="STOP_MARKET"):
    return {
        "symbol": SYM, "algoId": algo_id, "orderType": typ,
        "side": "BUY" if side == "SHORT" else "SELL", "positionSide": side,
        "closePosition": False, "triggerPrice": trigger, "quantity": qty,
    }


def observe(tmp_path, w, algos, *, hedge=True, opens=None, now=None):
    return sm.observe_account(w, tmp_path, open_orders=[] if opens is None else opens, algo_orders=algos, hedge=hedge, now=now)


def rec(tmp_path, side="SHORT"):
    return sm.state_of(tmp_path, SYM, side)


def closes(tmp_path):
    return json.loads((tmp_path / sm.SM_NAME).read_text(encoding="utf-8"))["closes"]


class Q:
    """Exchange stub answering order-status queries."""

    def __init__(self, algos=None, orders=None):
        self.algos = algos or {}
        self.orders = orders or {}
        self.calls = 0

    async def query_algo_order(self, *, algo_id=None, client_algo_id=""):
        self.calls += 1
        v = self.algos.get(algo_id)
        if isinstance(v, Exception) or v is None:
            raise v or BinanceApiError(-2013, "not found")
        return v

    async def query_order(self, symbol, *, order_id=None, client_order_id=""):
        self.calls += 1
        v = self.orders.get(order_id)
        if isinstance(v, Exception) or v is None:
            raise v or BinanceApiError(-2013, "not found")
        return v


def protected(tmp_path, side="SHORT"):
    w = writer({"E": pos(side)})
    observe(tmp_path, w, [algo(side, 0.21 if side == "SHORT" else 0.19)])
    assert rec(tmp_path, side)["state"] == sm.PROTECTED
    return w


# --- observation -------------------------------------------------------------
def test_stop_vanished_from_book_is_missing_unverified_not_naked(tmp_path):
    w = protected(tmp_path)
    observe(tmp_path, w, [])
    r = rec(tmp_path)
    assert r["state"] == sm.MISSING_UNVERIFIED and r["missing"]["ids"] == ["algoId:11"]
    assert not sm.may_flatten_unprotected(tmp_path, SYM, "SHORT")[0]
    assert not sm.may_restore_protection(tmp_path, SYM, "SHORT")[0]


def test_book_or_mode_unknown_is_unknown(tmp_path):
    w = protected(tmp_path)
    observe(tmp_path, w, None)
    assert rec(tmp_path)["state"] == sm.UNKNOWN
    observe(tmp_path, w, [algo()], hedge=None)
    assert rec(tmp_path)["state"] == sm.UNKNOWN
    assert not sm.may_flatten_unprotected(tmp_path, SYM, "SHORT")[0]
    assert not sm.may_restore_protection(tmp_path, SYM, "SHORT")[0]


def test_take_profit_only_is_not_protection(tmp_path):
    w = writer({"E": pos()})
    observe(tmp_path, w, [algo(trigger=0.19, typ="TAKE_PROFIT_MARKET")])
    r = rec(tmp_path)
    assert r["state"] == sm.NAKED_CONFIRMED and r["why"] == "NO_STOP_ON_RECORD"


def test_desired_and_confirmed_are_separate(tmp_path):
    w = protected(tmp_path)
    w._state.agents = {SYM: SimpleNamespace(v5_state={"position": {"side": "SHORT", "stop_loss": 0.205}})}
    observe(tmp_path, w, [algo()])
    r = rec(tmp_path)
    assert r["desired_stop"] == 0.205 and r["confirmed"]["trigger"] == 0.21


# --- verification ------------------------------------------------------------
def test_missing_stop_still_alive_returns_to_protected(tmp_path):
    w = protected(tmp_path)
    observe(tmp_path, w, [])
    asyncio.run(sm.verify_pending(Q(algos={11: {"algoStatus": "NEW"}}), tmp_path))
    assert rec(tmp_path)["state"] == sm.PROTECTED


def test_triggered_keeps_exit_responsibility(tmp_path):
    w = protected(tmp_path)
    observe(tmp_path, w, [])
    asyncio.run(sm.verify_pending(Q(algos={11: {"algoStatus": "TRIGGERED", "actualOrderId": 0}}), tmp_path))
    r = rec(tmp_path)
    assert r["state"] == sm.TRIGGERED
    assert not sm.may_restore_protection(tmp_path, SYM, "SHORT")[0]
    assert not sm.may_flatten_unprotected(tmp_path, SYM, "SHORT")[0]
    observe(tmp_path, w, [])  # sticky while position open
    assert rec(tmp_path)["state"] == sm.TRIGGERED


def test_algo_finished_is_not_flat_and_partial_fill_leaves_remainder_naked(tmp_path):
    w = protected(tmp_path)
    observe(tmp_path, w, [])
    q = Q(
        algos={11: {"algoStatus": "FINISHED", "actualOrderId": 501}},
        orders={501: {"status": "PARTIALLY_FILLED", "executedQty": "40"}},
    )
    asyncio.run(sm.verify_pending(q, tmp_path))
    r = rec(tmp_path)
    assert r["state"] == sm.TRIGGERED and r["triggered"]["filled"] == 40.0
    assert not sm.may_restore_protection(tmp_path, SYM, "SHORT")[0]
    assert not sm.may_flatten_unprotected(tmp_path, SYM, "SHORT")[0]
    # Execution order ends with only 40 filled, but the book has not shown the remainder yet.
    q.orders[501] = {"status": "EXPIRED", "executedQty": "40"}
    asyncio.run(sm.verify_pending(q, tmp_path))
    r = rec(tmp_path)
    assert r["state"] == sm.TRIGGERED and r["why"] == "STOP_PARTIAL_AWAIT_BOOK"
    # Book now shows the true remainder of 60.
    w._state.exchange_positions = {"E": pos(qty=60.0)}
    observe(tmp_path, w, [])
    asyncio.run(sm.verify_pending(q, tmp_path))
    r = rec(tmp_path)
    assert r["state"] == sm.NAKED_CONFIRMED and r["why"] == "STOP_EXEC_TERMINAL_REMAINDER_OPEN"
    assert r["remainder"] == 60.0
    assert sm.may_restore_protection(tmp_path, SYM, "SHORT")[0]


def test_partial_remainder_with_other_valid_stop_is_protected(tmp_path):
    w = protected(tmp_path)
    observe(tmp_path, w, [])
    q = Q(algos={11: {"algoStatus": "FINISHED", "actualOrderId": 501}}, orders={501: {"status": "EXPIRED", "executedQty": "40"}})
    w._state.exchange_positions = {"E": pos(qty=60.0)}
    observe(tmp_path, w, [])
    asyncio.run(sm.verify_pending(q, tmp_path))
    assert rec(tmp_path)["state"] == sm.NAKED_CONFIRMED
    observe(tmp_path, w, [algo(qty=60.0, algo_id=12)])
    assert rec(tmp_path)["state"] == sm.PROTECTED
    assert not sm.may_flatten_unprotected(tmp_path, SYM, "SHORT")[0]


def test_full_stop_fill_with_stale_book_awaits_flat(tmp_path):
    w = protected(tmp_path)
    observe(tmp_path, w, [])
    q = Q(algos={11: {"algoStatus": "FINISHED", "actualOrderId": 501}}, orders={501: {"status": "FILLED", "executedQty": "100"}})
    asyncio.run(sm.verify_pending(q, tmp_path))
    r = rec(tmp_path)
    assert r["state"] == sm.TRIGGERED and r["why"] == "STOP_FILLED_AWAIT_FLAT"
    assert not sm.may_flatten_unprotected(tmp_path, SYM, "SHORT")[0]
    w._state.exchange_positions = {}
    observe(tmp_path, w, [])
    assert closes(tmp_path)[-1]["reason"] == sm.FLAT_BY_STOP


def test_triggered_child_cancelled_reevaluates_remainder(tmp_path):
    w = protected(tmp_path)
    observe(tmp_path, w, [])
    q = Q(algos={11: {"algoStatus": "FINISHED", "actualOrderId": 501}}, orders={501: {"status": "NEW", "executedQty": "0"}})
    asyncio.run(sm.verify_pending(q, tmp_path))
    assert rec(tmp_path)["state"] == sm.TRIGGERED
    q.orders[501] = {"status": "CANCELED", "executedQty": "0"}
    asyncio.run(sm.verify_pending(q, tmp_path))
    r = rec(tmp_path)
    assert r["state"] == sm.NAKED_CONFIRMED and r["why"] == "STOP_GONE_WITHOUT_FILL"


def test_algo_finished_without_actual_order_is_unknown(tmp_path):
    w = protected(tmp_path)
    observe(tmp_path, w, [])
    asyncio.run(sm.verify_pending(Q(algos={11: {"algoStatus": "FINISHED"}}), tmp_path))
    r = rec(tmp_path)
    assert r["state"] == sm.MISSING_UNVERIFIED and r["why"] == "VERIFY_QUERY_UNKNOWN"


def test_query_failure_keeps_state(tmp_path):
    w = protected(tmp_path)
    observe(tmp_path, w, [])
    asyncio.run(sm.verify_pending(Q(algos={11: RuntimeError("timeout")}), tmp_path))
    r = rec(tmp_path)
    assert r["state"] == sm.MISSING_UNVERIFIED and r["why"] == "VERIFY_QUERY_UNKNOWN"
    assert not sm.may_flatten_unprotected(tmp_path, SYM, "SHORT")[0]


def test_cancelled_without_fill_is_naked_confirmed(tmp_path):
    w = protected(tmp_path)
    observe(tmp_path, w, [])
    asyncio.run(sm.verify_pending(Q(algos={11: {"algoStatus": "CANCELED"}}), tmp_path))
    r = rec(tmp_path)
    assert r["state"] == sm.NAKED_CONFIRMED and r["why"] == "STOP_GONE_WITHOUT_FILL"
    assert sm.may_flatten_unprotected(tmp_path, SYM, "SHORT")[0]


def test_regular_stop_still_new_is_alive(tmp_path):
    w = writer({"E": pos()})
    reg = {"symbol": SYM, "orderId": 77, "type": "STOP_MARKET", "side": "BUY", "positionSide": "SHORT",
           "stopPrice": 0.21, "origQty": 100.0}
    observe(tmp_path, w, [], opens=[reg])
    observe(tmp_path, w, [], opens=[])
    asyncio.run(sm.verify_pending(Q(orders={77: {"status": "NEW", "executedQty": "0"}}), tmp_path))
    assert rec(tmp_path)["state"] == sm.PROTECTED


# --- flat outcomes -----------------------------------------------------------
def test_flat_with_stop_fill_is_flat_by_stop(tmp_path):
    w = protected(tmp_path)
    w._state.exchange_positions = {}
    observe(tmp_path, w, [])
    assert rec(tmp_path)["state"] == sm.FLAT_VERIFY
    q = Q(algos={11: {"algoStatus": "FINISHED", "actualOrderId": 9}}, orders={9: {"status": "FILLED", "executedQty": "100"}})
    asyncio.run(sm.verify_pending(q, tmp_path))
    c = closes(tmp_path)[-1]
    assert c["reason"] == sm.FLAT_BY_STOP and c["reason_cn"] == "交易所止损成交"
    assert rec(tmp_path) == {}


def test_flat_with_stop_cancelled_and_no_exit_is_reason_pending(tmp_path):
    w = protected(tmp_path)
    w._state.exchange_positions = {}
    observe(tmp_path, w, [])
    asyncio.run(sm.verify_pending(Q(algos={11: {"algoStatus": "CANCELED"}}), tmp_path))
    c = closes(tmp_path)[-1]
    assert c["reason"] == sm.FLAT_REASON_PENDING and c["reason_cn"] == "已平仓／原因待核对"


def test_flat_with_system_exit_in_flight(tmp_path):
    w = protected(tmp_path)
    assert sm.begin_exit(tmp_path, SYM, "SHORT", reason="TIME_EXIT", coid="V5C_1")[0]
    w._state.exchange_positions = {}
    observe(tmp_path, w, [])
    asyncio.run(sm.verify_pending(Q(algos={11: {"algoStatus": "CANCELED"}}), tmp_path))
    c = closes(tmp_path)[-1]
    assert c["reason"] == sm.FLAT_BY_SYSTEM_EXIT
    assert sm.exit_in_flight(tmp_path, SYM, "SHORT") is None


def test_flat_while_stop_execution_working_stays_verify(tmp_path):
    w = protected(tmp_path)
    w._state.exchange_positions = {}
    observe(tmp_path, w, [])
    q = Q(algos={11: {"algoStatus": "TRIGGERED", "actualOrderId": 9}}, orders={9: {"status": "PARTIALLY_FILLED", "executedQty": "60"}})
    asyncio.run(sm.verify_pending(q, tmp_path))
    assert rec(tmp_path)["state"] == sm.FLAT_VERIFY


# --- unified exit intents ----------------------------------------------------
class ExitQ:
    """Exchange stub for close-order verification."""

    def __init__(self):
        self.order = BinanceApiError(-2013, "Order does not exist.")
        self.history: list[dict] = []
        self.trades: list[dict] = []
        self.hedge_mode = True

    async def query_order(self, symbol, *, order_id=None, client_order_id=""):
        if isinstance(self.order, Exception):
            raise self.order
        return dict(self.order)

    async def get_all_orders(self, symbol, limit=20, *, start_time_ms=None):
        return list(self.history)

    async def get_user_trades(self, symbol, limit=20, *, start_time_ms=None, end_time_ms=None, from_id=None):
        return list(self.trades)


def test_duplicate_exit_intent_refused_while_claim_active(tmp_path):
    t0 = time.time()
    assert sm.begin_exit(tmp_path, SYM, "SHORT", reason="UNPROTECTED", coid="V5U_1", now=t0)[0]
    ok, why = sm.begin_exit(tmp_path, SYM, "SHORT", reason="STOP_REJECT", coid="V5C_2", now=t0 + 1)
    assert not ok and why.startswith("EXIT_IN_FLIGHT:V5U_1")
    sm.finish_exit(tmp_path, SYM, "SHORT", status="UNKNOWN", detail="timeout")
    # TTL expiry alone never frees the claim.
    for dt in (sm.exit_intent_ttl_s() + 1, 3600, 86400):
        assert not sm.begin_exit(tmp_path, SYM, "SHORT", reason="X", coid="V5C_3", now=t0 + dt)[0]
    inflight = sm.exit_in_flight(tmp_path, SYM, "SHORT", now=t0 + 3600)
    assert inflight and inflight["verify_due"]


def test_failed_send_releases_claim(tmp_path):
    assert sm.begin_exit(tmp_path, SYM, "SHORT", reason="UNPROTECTED", coid="V5U_1")[0]
    sm.finish_exit(tmp_path, SYM, "SHORT", status="FAILED")
    assert sm.begin_exit(tmp_path, SYM, "SHORT", reason="Y", coid="V5C_4")[0]


def test_exit_timeout_restart_ttl_then_late_fill_never_double_closes(tmp_path):
    t0 = time.time()
    assert sm.begin_exit(tmp_path, SYM, "SHORT", reason="UNPROTECTED", coid="V5U_1", now=t0)[0]
    sm.finish_exit(tmp_path, SYM, "SHORT", status="UNKNOWN", detail="ReadTimeout")
    q = ExitQ()
    # "Restart": nothing in memory, only the file. TTL passes; order not found yet.
    for dt in (sm.exit_intent_ttl_s() + 5, 300, 600):
        out = asyncio.run(sm.verify_exits(q, tmp_path, now=t0 + dt))
        assert out[f"{SYM}|SHORT"].startswith("KEEP:NOT_FOUND_EVIDENCE_OPEN")
        assert not sm.begin_exit(tmp_path, SYM, "SHORT", reason="RETRY", coid="V5U_2", now=t0 + dt)[0]
    # Original close surfaces as working, then filled.
    q.order = {"status": "PARTIALLY_FILLED", "executedQty": "40"}
    assert asyncio.run(sm.verify_exits(q, tmp_path, now=t0 + 700))[f"{SYM}|SHORT"] == "KEEP:ORDER_WORKING:PARTIALLY_FILLED"
    assert not sm.begin_exit(tmp_path, SYM, "SHORT", reason="RETRY", coid="V5U_2", now=t0 + 700)[0]
    q.order = {"status": "FILLED", "executedQty": "100"}
    assert asyncio.run(sm.verify_exits(q, tmp_path, now=t0 + 800))[f"{SYM}|SHORT"] == "DONE"
    hist = json.loads((tmp_path / sm.SM_NAME).read_text(encoding="utf-8"))["exit_history"][-1]
    assert hist["verify"]["executed_qty"] == 100.0 and hist["coid"] == "V5U_1"
    # Only now may a remainder (if any) be handled by a new claim.
    assert sm.begin_exit(tmp_path, SYM, "SHORT", reason="REMAINDER", coid="V5U_3", now=t0 + 801)[0]


def test_exit_not_found_released_only_when_evidence_closes(tmp_path):
    t0 = time.time()
    assert sm.begin_exit(tmp_path, SYM, "SHORT", reason="UNPROTECTED", coid="V5U_1", now=t0)[0]
    sm.finish_exit(tmp_path, SYM, "SHORT", status="UNKNOWN")
    q = ExitQ()
    q.trades = [{"side": "BUY", "orderId": 9, "qty": "100"}]  # a close fill no known order explains
    assert "UNATTRIBUTED_CLOSE_FILL" in asyncio.run(sm.verify_exits(q, tmp_path, now=t0 + 2000))[f"{SYM}|SHORT"]
    q.history = [{"orderId": 9, "clientOrderId": "V5U_1"}]  # identity appears in history: still open
    assert "IDENTITY_IN_HISTORY" in asyncio.run(sm.verify_exits(q, tmp_path, now=t0 + 2010))[f"{SYM}|SHORT"]
    q.history, q.trades = [], []
    assert asyncio.run(sm.verify_exits(q, tmp_path, now=t0 + 2020))[f"{SYM}|SHORT"] == "NEVER_ACCEPTED"
    assert sm.begin_exit(tmp_path, SYM, "SHORT", reason="RETRY", coid="V5U_2", now=t0 + 2021)[0]


def test_exit_query_failure_keeps_claim(tmp_path):
    t0 = time.time()
    assert sm.begin_exit(tmp_path, SYM, "SHORT", reason="UNPROTECTED", coid="V5U_1", now=t0)[0]
    q = ExitQ()
    q.order = RuntimeError("timeout")
    assert asyncio.run(sm.verify_exits(q, tmp_path, now=t0 + 5000))[f"{SYM}|SHORT"].startswith("KEEP:QUERY_UNKNOWN")
    assert not sm.begin_exit(tmp_path, SYM, "SHORT", reason="RETRY", coid="V5U_2", now=t0 + 5001)[0]


def test_unreadable_ledger_refuses_exit_claim_and_flatten(tmp_path):
    (tmp_path / sm.SM_NAME).write_text("{bad", encoding="utf-8")
    assert not sm.begin_exit(tmp_path, SYM, "SHORT", reason="X", coid="V5U_1")[0]
    assert not sm.may_flatten_unprotected(tmp_path, SYM, "SHORT")[0]


# --- -2021 -------------------------------------------------------------------
@pytest.mark.parametrize(
    "kw,action",
    [
        (dict(position_qty=None), "UNKNOWN"),
        (dict(position_qty=0.0), "FLAT"),
        (dict(last_price=0.205), "REPAIR"),           # short stop 0.21 not crossed on CONTRACT_PRICE
        (dict(last_price=0.212, exit_inflight=True), "WAIT"),
        (dict(last_price=0.212), "EXIT"),
        (dict(working_type="MARK_PRICE", last_price=0.212, mark_price=0.208), "REPAIR"),
        (dict(last_price=0.0), "UNKNOWN"),
    ],
)
def test_assess_stop_reject(kw, action):
    base = dict(side="SHORT", stop=0.21, working_type="CONTRACT_PRICE", last_price=0.2, mark_price=0.2,
                position_qty=100.0, exit_inflight=False)
    base.update(kw)
    assert sm.assess_stop_reject(**base)[0] == action


def test_assess_stop_reject_is_symmetric():
    long_ = sm.assess_stop_reject(side="LONG", stop=0.19, working_type="CONTRACT_PRICE", last_price=0.188,
                                  mark_price=0.0, position_qty=1.0, exit_inflight=False)
    short = sm.assess_stop_reject(side="SHORT", stop=0.21, working_type="CONTRACT_PRICE", last_price=0.212,
                                  mark_price=0.0, position_qty=1.0, exit_inflight=False)
    assert long_[0] == short[0] == "EXIT"


# --- close labels --------------------------------------------------------------
@pytest.mark.parametrize(
    "src,coid,cn",
    [
        ("TAKE_PROFIT_MARKET", "", "交易所止盈"),
        ("TRAILING_STOP_MARKET", "", "交易所跟踪止损"),
        ("STOP_MARKET", "", "交易所止损"),
        ("", "V5S_ENA_1", "交易所止损"),
        ("", "V5U_ENA_1", "无保护平仓"),
        ("", "V5C_ENA_1", "系统平仓"),
        ("", "aos_123", "已平仓／原因待核对"),
        ("", "", "已平仓／原因待核对"),
    ],
)
def test_close_label_comes_from_link_not_pnl(src, coid, cn):
    assert sm.exit_reason_cn_from_link(src, coid) == cn
