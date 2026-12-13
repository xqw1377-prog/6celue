"""Step 4 offline acceptance: execution responsibility chain.

1. Reservation -> position risk handover survives a crash at every persist boundary.
2. Stop replacement never leaves a protection gap or a duplicate close.
"""
from __future__ import annotations

import asyncio
import json
import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from engine.live import portfolio_risk_budget as prb
from exchange.binance_client import BinanceApiError, OrderResult

from test_risk_handover_integration import (  # noqa: E402
    SYM,
    FakeExchange,
    admit_for,
    doc,
    execute,
    make_agent,
    make_writer,
    owned,
)


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    prb.reset_for_tests()
    monkeypatch.setenv("V5_KILL_SWITCH_MAX_DRAWDOWN_PCT", "0.25")
    monkeypatch.setenv("V5_RISK_RECONCILE_MIN_AGE_S", "0")
    monkeypatch.setattr(prb, "_intent_inflight", lambda sym, now: False)
    yield
    prb.reset_for_tests()


# ---------------------------------------------------------------------------
# 1. Crash at each persist boundary
# ---------------------------------------------------------------------------
class Crash(BaseException):
    """Process death: not caught by ``except Exception`` handlers."""


# save #1 admit, #2 rekey, #3 SUBMITTED, #4 fill handover
@pytest.mark.parametrize("k", [1, 2, 3, 4])
@pytest.mark.parametrize("when", ["before_replace", "after_replace"])
def test_crash_at_every_persist_boundary_never_loses_ownership(tmp_path, monkeypatch, k, when):
    w = make_writer(tmp_path)
    client = FakeExchange(
        place_result=OrderResult(order_id=7, status="FILLED", executed_qty=100.0, avg_price=0.2, client_order_id="V5O_ENA_T1")
    )
    real_save = prb._save
    calls = {"n": 0}

    def crashing_save(state_dir, d):
        calls["n"] += 1
        if calls["n"] == k:
            if when == "after_replace":
                real_save(state_dir, d)
            raise Crash(f"died at save {k} {when}")
        real_save(state_dir, d)

    monkeypatch.setattr(prb, "_save", crashing_save)
    with pytest.raises(Crash):
        key = admit_for(w, tmp_path)
        agent = make_agent(client, w)
        execute(agent, key)
    monkeypatch.setattr(prb, "_save", real_save)

    # On disk right after the crash: if anything reached the exchange, someone owns its risk.
    res, row = owned(tmp_path)
    if client.place_calls:
        assert res > 0 or row > 0, (k, when, doc(tmp_path))

    # Restart: fresh memory, reconcile against the exchange truth.
    prb.reset_for_tests()
    sent = bool(client.place_calls)
    client.query = (
        {"status": "FILLED", "executedQty": "100", "avgPrice": "0.2"} if sent
        else BinanceApiError(-2013, "Order does not exist.")
    )
    asyncio.run(prb.reconcile_reservations(client, tmp_path, state_writer=w))
    res2, row2 = owned(tmp_path)
    if sent:
        assert (res2, row2) == (0.0, 100.0), (k, when)
        return
    assert row2 == 0.0
    left = {key: r["status"] for key, r in doc(tmp_path)["reservations"].items()}
    if prb.ST_SUBMITTED in left.values():
        # Marked submitted but never sent: conservatively over-reserved until evidence closes.
        assert res2 > 0
    elif left:
        # Unsubmitted: the sweep revokes it and it can never be submitted afterwards.
        prb.sync_risk_book(w, tmp_path, open_orders=[], algo_orders=[], hedge=True, now=time.time() + 500)
        assert not doc(tmp_path)["reservations"]
        assert not prb.mark_reservation(tmp_path, next(iter(left)), prb.ST_SUBMITTED)


def test_partial_tmp_write_leaves_previous_document(tmp_path, monkeypatch):
    w = make_writer(tmp_path)
    key = admit_for(w, tmp_path)
    before = (tmp_path / prb.LEDGER_NAME).read_text(encoding="utf-8")

    def torn_replace(src, dst):
        raise Crash("died before rename")

    monkeypatch.setattr(prb.os, "replace", torn_replace)
    with pytest.raises(Crash):
        prb.transfer_fill(tmp_path, key, filled_qty=100.0, avg_price=0.2, done=True)
    monkeypatch.undo()
    assert (tmp_path / prb.LEDGER_NAME).read_text(encoding="utf-8") == before
    assert key in json.loads(before)["reservations"]


# ---------------------------------------------------------------------------
# 2. Stop replacement
# ---------------------------------------------------------------------------
OLD = {"symbol": SYM, "algoId": 1, "orderType": "STOP_MARKET", "side": "BUY", "positionSide": "SHORT",
       "triggerPrice": 0.21, "quantity": 100.0}


class StopBook:
    """Mock exchange for stop replacement; every mutating call is logged in order."""

    def __init__(self, *, positions, place=None, cancel_error=None):
        self.positions = list(positions)
        self.book = [dict(OLD)]
        self.calls: list[tuple] = []
        self.place = place
        self.cancel_error = cancel_error
        self.close_calls = 0
        self.hedge_mode = True

    async def get_position(self, symbol):
        p = self.positions.pop(0) if len(self.positions) > 1 else self.positions[0]
        return dict(p) if p else None

    async def place_stop_market_order(self, *, symbol, side, quantity, stop_price, position_side, client_order_id=""):
        self.calls.append(("place", stop_price, quantity))
        r = self.place or OrderResult(order_id=2, status="NEW", client_order_id=client_order_id)
        if not r.error:
            self.book.append({**OLD, "algoId": 2, "triggerPrice": stop_price, "clientAlgoId": client_order_id})
        return r

    async def cancel_algo_order(self, *, symbol, algo_id=None, client_algo_id=None):
        self.calls.append(("cancel", algo_id))
        if self.cancel_error and algo_id == 1:
            raise self.cancel_error
        self.book = [o for o in self.book if o.get("algoId") != algo_id]

    async def cancel_order(self, **kw):
        self.calls.append(("cancel_order", kw))

    async def get_open_orders(self, symbol=None):
        return []

    async def get_open_algo_orders(self, symbol=None):
        return [dict(o) for o in self.book]

    async def close_position(self, *a, **k):
        self.close_calls += 1


def pos(qty):
    return {"symbol": SYM, "positionAmt": str(-qty), "positionSide": "SHORT", "entryPrice": "0.2"} if qty else None


def trail_agent(tmp_path, client, monkeypatch, *, book_unknown=False):
    import engine.live.agent as agent_mod

    monkeypatch.setattr(agent_mod, "reconcile_stop_market_after_place_error", AsyncMock(return_value=None))
    w = make_writer(tmp_path)
    agent = make_agent(client, w)
    agent.state.position_open = True
    agent._exchange_position_side = lambda s: "SHORT"
    agent._ensure_protective_stop = AsyncMock()

    async def book():
        if book_unknown:
            from engine.live.protection_truth import ProtectionBookUnknown

            raise ProtectionBookUnknown("algo book null")
        return [dict(o) for o in client.book]

    agent._get_protective_orders = book
    return agent, agent_mod


def trail_evt(agent_mod, stop=0.205):
    return SimpleNamespace(
        event=agent_mod.EventType.TRAIL_UPDATE, side=SimpleNamespace(value="SHORT"), new_trail_stop=stop,
        best_r=1.0, instruction_source="", audit_id="", to_dict=lambda: {},
    )


def test_new_stop_rejected_keeps_old(tmp_path, monkeypatch):
    c = StopBook(positions=[pos(100)], place=OrderResult(error="[-2021] Order would immediately trigger."))
    agent, mod = trail_agent(tmp_path, c, monkeypatch)
    asyncio.run(agent._process_event(trail_evt(mod)))
    assert c.calls == [("place", 0.205, 100.0)]
    assert [o["algoId"] for o in c.book] == [1]
    assert c.close_calls == 0


def test_old_retired_only_after_new_ack(tmp_path, monkeypatch):
    c = StopBook(positions=[pos(100)])
    agent, mod = trail_agent(tmp_path, c, monkeypatch)
    asyncio.run(agent._process_event(trail_evt(mod)))
    assert c.calls == [("place", 0.205, 100.0), ("cancel", 1)]
    assert [o["algoId"] for o in c.book] == [2]


def test_trail_never_loosens_resting_stop(tmp_path, monkeypatch):
    c = StopBook(positions=[pos(100)])
    agent, mod = trail_agent(tmp_path, c, monkeypatch)
    evt = trail_evt(mod, stop=0.215)
    evt.instruction_source, evt.audit_id = "hermes_stoploss", "HSL_X"
    asyncio.run(agent._process_event(evt))
    assert [x for x in c.calls if x[0] == "place"] == [] and ("cancel", 1) not in c.calls
    assert [o["algoId"] for o in c.book] == [1] and c.close_calls == 0


@pytest.mark.parametrize("side,new,resting,loosens", [
    ("LONG", 0.4902, 0.4974, True), ("LONG", 0.4990, 0.4974, False),
    ("SHORT", 0.215, 0.21, True), ("SHORT", 0.205, 0.21, False),
])
def test_stop_would_loosen_is_symmetric(side, new, resting, loosens):
    from engine.live.exec_safety import stop_would_loosen

    hedge = {"orderType": "STOP_MARKET", "positionSide": side, "triggerPrice": str(resting)}
    one_way = {"type": "STOP_MARKET", "positionSide": "BOTH", "side": "SELL" if side == "LONG" else "BUY", "stopPrice": str(resting)}
    tp = {"orderType": "TAKE_PROFIT_MARKET", "positionSide": side, "triggerPrice": str(resting * (1.5 if side == "LONG" else 0.5))}
    other_leg = {"orderType": "STOP_MARKET", "positionSide": "SHORT" if side == "LONG" else "LONG", "triggerPrice": "1"}
    for book in ([hedge, tp, other_leg], [one_way]):
        assert bool(stop_would_loosen(side, new, book)) is loosens
    assert stop_would_loosen(side, new, []) == 0.0


def test_book_unknown_keeps_old_stop(tmp_path, monkeypatch):
    c = StopBook(positions=[pos(100)])
    agent, mod = trail_agent(tmp_path, c, monkeypatch, book_unknown=True)
    asyncio.run(agent._process_event(trail_evt(mod)))
    assert ("cancel", 1) not in c.calls
    assert c.close_calls == 0


def test_old_stop_fires_during_replacement_no_duplicate_close(tmp_path, monkeypatch):
    # Old stop filled between our read and the cancel: cancel says unknown order, position goes flat.
    c = StopBook(positions=[pos(100), None, None, None], cancel_error=BinanceApiError(-2011, "Unknown order sent."))
    agent, mod = trail_agent(tmp_path, c, monkeypatch)
    asyncio.run(agent._process_event(trail_evt(mod)))
    assert c.close_calls == 0
    assert c.calls[0] == ("place", 0.205, 100.0)
    # Flat confirmed by two reads: the orphan replacement is cleaned up.
    assert ("cancel", 2) in c.calls


def test_stale_flat_read_does_not_strip_live_protection(tmp_path, monkeypatch):
    # After ACK the first position read is stale-flat, the re-read shows the position.
    c = StopBook(positions=[pos(100), None, pos(100)])
    agent, mod = trail_agent(tmp_path, c, monkeypatch)
    asyncio.run(agent._process_event(trail_evt(mod)))
    assert ("cancel", 2) not in c.calls
    assert [o["algoId"] for o in c.book] == [2]
    assert c.close_calls == 0


def test_cleanup_with_live_position_places_before_retiring(tmp_path, monkeypatch):
    monkeypatch.setenv("MAX_PROTECTIVE_ORDERS_PER_SYMBOL", "0")
    c = StopBook(positions=[pos(100)])
    agent, mod = trail_agent(tmp_path, c, monkeypatch)
    agent.trader._position = SimpleNamespace(stop_loss=0.21)
    asyncio.run(agent._cleanup_residual_protective_orders(context="TEST", expect_position_open=False))
    assert c.calls[0][0] == "place"
    assert c.calls.index(("cancel", 1)) > 0
    assert c.close_calls == 0


def test_cleanup_with_live_position_and_failed_replacement_keeps_old(tmp_path, monkeypatch):
    c = StopBook(positions=[pos(100)], place=OrderResult(error="[-2021] Order would immediately trigger."))
    agent, mod = trail_agent(tmp_path, c, monkeypatch)
    agent.trader._position = SimpleNamespace(stop_loss=0.21)
    asyncio.run(agent._cleanup_residual_protective_orders(context="TEST", expect_position_open=False))
    assert ("cancel", 1) not in c.calls
    assert [o["algoId"] for o in c.book] == [1]
