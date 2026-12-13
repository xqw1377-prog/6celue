"""Every close / reduce goes through one exit claim (protection_sm.guarded_close).

1. guarded_close outcomes: DEDUPED / FAILED / UNKNOWN / SENT / DONE / REFUSED.
2. Client leg selection: hedge mode never closes the wrong leg.
3. Each live path: no send while another exit owns the position; stops stay until replaced.
"""
from __future__ import annotations

import asyncio
import re
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from engine.live import protection_sm as sm
from exchange.binance_client import BinanceApiError, BinanceClient, OrderResult

from test_risk_handover_integration import SYM, make_agent, make_writer  # noqa: E402
from test_step4_offline_acceptance import OLD, StopBook, pos  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]


class Closer:
    """Exchange stub for close / reduce: every send is logged."""

    def __init__(self, *, result=None, raise_exc=None, status="NEW", query=None, legs=None):
        self.sent: list[dict] = []
        self.result = result
        self.raise_exc = raise_exc
        self.status = status
        self.query = query
        self.legs = legs if legs is not None else [{"symbol": SYM, "positionAmt": "-100", "positionSide": "SHORT"}]

    async def get_positions(self, symbols=None):
        return [dict(p) for p in self.legs]

    async def close_position(self, symbol, *, client_order_id="", position_side="", quantity=None):
        self.sent.append({"kind": "close", "coid": client_order_id, "ps": position_side, "qty": quantity})
        if self.raise_exc:
            raise self.raise_exc
        return self.result if self.result is not None else OrderResult(order_id=7, status=self.status, client_order_id=client_order_id)

    async def reduce_position(self, symbol, reduce_ratio, *, client_order_id="", position_side=""):
        self.sent.append({"kind": "reduce", "coid": client_order_id, "ps": position_side, "ratio": reduce_ratio})
        return OrderResult(order_id=8, status=self.status, client_order_id=client_order_id)

    async def query_order(self, symbol, *, client_order_id="", order_id=None):
        if isinstance(self.query, Exception):
            raise self.query
        return {"status": self.query or self.status, "executedQty": "0"}


def run(coro):
    return asyncio.run(coro)


def claim(tmp_path, side="SHORT"):
    return sm.exit_in_flight(tmp_path, SYM, side)


# ---------------------------------------------------------------------------
# 1. guarded_close outcomes
# ---------------------------------------------------------------------------
def test_second_exit_is_deduped_and_before_send_not_run(tmp_path):
    c = Closer(status="NEW")
    first = run(sm.guarded_close(c, tmp_path, SYM, "SHORT", reason="A", coid="V5C_1"))
    assert first.status == "SENT" and claim(tmp_path)["coid"] == "V5C_1"
    ran = []

    async def hook():
        ran.append(1)

    second = run(sm.guarded_close(c, tmp_path, SYM, "SHORT", reason="B", coid="V5C_2", before_send=hook))
    assert second.status == "DEDUPED"
    assert ran == [] and [s["coid"] for s in c.sent] == ["V5C_1"]


def test_terminal_readback_ends_claim(tmp_path):
    c = Closer(status="NEW", query="FILLED")
    out = run(sm.guarded_close(c, tmp_path, SYM, "SHORT", reason="A", coid="V5C_1"))
    assert out.status == "DONE" and claim(tmp_path) is None
    assert run(sm.guarded_close(c, tmp_path, SYM, "SHORT", reason="B", coid="V5C_2")).status == "DONE"


def test_definite_reject_releases_timeout_keeps(tmp_path):
    rej = Closer(result=OrderResult(error="[-2022] ReduceOnly Order is rejected."))
    assert run(sm.guarded_close(rej, tmp_path, SYM, "SHORT", reason="A", coid="V5C_1")).status == "FAILED"
    assert claim(tmp_path) is None

    tmo = Closer(raise_exc=TimeoutError("read timed out"))
    assert run(sm.guarded_close(tmo, tmp_path, SYM, "SHORT", reason="A", coid="V5C_2")).status == "UNKNOWN"
    assert claim(tmp_path)["status"] == "UNKNOWN"

    amb = Closer(result=OrderResult(error="[-1007] Timeout waiting for response from backend server."))
    assert not sm.exit_rejected_before_accept(amb.result.error)


def test_no_leg_sends_nothing_and_holds_no_claim(tmp_path):
    c = Closer(legs=[])
    out = run(sm.guarded_close(c, tmp_path, SYM, "", reason="A", coid="V5C_1"))
    assert out.status == "FAILED" and out.why == "NO_LEG" and c.sent == [] and claim(tmp_path) is None


def test_two_hedge_legs_without_side_refused(tmp_path):
    c = Closer(legs=[
        {"symbol": SYM, "positionAmt": "5", "positionSide": "LONG"},
        {"symbol": SYM, "positionAmt": "-5", "positionSide": "SHORT"},
    ])
    out = run(sm.guarded_close(c, tmp_path, SYM, "", reason="A", coid="V5C_1"))
    assert out.status == "REFUSED" and c.sent == []


def test_claim_is_per_leg_and_side_spelling_agnostic(tmp_path):
    c = Closer(status="NEW")
    assert run(sm.guarded_close(c, tmp_path, SYM, "SELL", reason="A", coid="V5C_1")).status == "SENT"
    assert run(sm.guarded_close(c, tmp_path, SYM, "SHORT", reason="B", coid="V5C_2")).status == "DEDUPED"
    assert run(sm.guarded_close(c, tmp_path, SYM, "LONG", reason="C", coid="V5C_3")).status == "SENT"
    assert [s["ps"] for s in c.sent] == ["SHORT", "LONG"]


# ---------------------------------------------------------------------------
# 2. Client leg selection
# ---------------------------------------------------------------------------
def bare_client(rows):
    cli = BinanceClient.__new__(BinanceClient)
    cli.get_positions = AsyncMock(return_value=rows)
    cli._format_qty_price = AsyncMock(side_effect=lambda s, quantity, **k: (f"{quantity:g}", None, None))
    cli._request = AsyncMock(side_effect=lambda m, p, params=None, signed=False, **k: {**params, "orderId": 1, "status": "NEW"})
    cli.place_market_order = AsyncMock(return_value=OrderResult(order_id=2, status="NEW"))
    return cli


HEDGE = [
    {"symbol": SYM, "positionAmt": "30", "positionSide": "LONG"},
    {"symbol": SYM, "positionAmt": "-100", "positionSide": "SHORT"},
]


def test_hedge_close_picks_requested_leg():
    cli = bare_client(HEDGE)
    run(cli.close_position(SYM, client_order_id="V5C_1", position_side="SHORT"))
    params = cli._request.await_args.kwargs["params"]
    assert params["side"] == "BUY" and params["positionSide"] == "SHORT" and params["quantity"] == "100"
    assert "reduceOnly" not in params


def test_hedge_close_without_side_never_sends():
    cli = bare_client(HEDGE)
    out = run(cli.close_position(SYM, client_order_id="V5C_1"))
    assert out.error.startswith("AMBIGUOUS_HEDGE_LEG") and cli._request.await_count == 0
    assert sm.exit_rejected_before_accept(out.error)


def test_close_quantity_caps_and_missing_leg_is_none():
    cli = bare_client(HEDGE)
    run(cli.close_position(SYM, client_order_id="V5C_1", position_side="LONG", quantity=10))
    params = cli._request.await_args.kwargs["params"]
    assert params["side"] == "SELL" and params["quantity"] == "10"
    one_way = bare_client([{"symbol": SYM, "positionAmt": "-100", "positionSide": "BOTH"}])
    assert run(one_way.close_position(SYM, position_side="LONG")) is None
    assert one_way._request.await_count == 0


def test_reduce_uses_requested_leg():
    cli = bare_client(HEDGE)
    run(cli.reduce_position(SYM, 0.5, client_order_id="V5R_1", position_side="SHORT"))
    kw = cli.place_market_order.await_args.kwargs
    assert kw["side"] == "BUY" and kw["position_side"] == "SHORT" and kw["quantity"] == 50.0


# ---------------------------------------------------------------------------
# 3. Live paths
# ---------------------------------------------------------------------------
def test_no_direct_close_outside_guarded_close():
    pat = re.compile(r"\.(close_position|reduce_position|close_all_positions)\(")
    hits = []
    for p in (ROOT / "engine").rglob("*.py"):
        if p.name == "protection_sm.py":
            continue
        for i, line in enumerate(p.read_text(encoding="utf-8").splitlines(), 1):
            if pat.search(line):
                hits.append(f"{p.relative_to(ROOT)}:{i}")
    assert hits == []


class ReduceBook(StopBook):
    def __init__(self, **kw):
        super().__init__(**kw)
        self.reduce_calls: list[tuple] = []

    async def reduce_position(self, symbol, reduce_ratio, *, client_order_id="", position_side=""):
        self.calls.append(("reduce", reduce_ratio, position_side))
        return OrderResult(order_id=5, status="FILLED", client_order_id=client_order_id)

    async def query_order(self, symbol, *, client_order_id="", order_id=None):
        return {"status": "FILLED"}

    async def get_positions(self, symbols=None):
        p = self.positions[0]
        return [dict(p)] if p else []


def reduce_agent(tmp_path, client, monkeypatch):
    import engine.live.agent as agent_mod

    monkeypatch.setattr(agent_mod, "reconcile_stop_market_after_place_error", AsyncMock(return_value=None))
    monkeypatch.setattr(agent_mod, "_backfill_trade_history_from_exchange", AsyncMock(return_value=0))
    w = make_writer(tmp_path)
    w._state.system_start_time = 0.0
    agent = make_agent(client, w)
    agent.state.position_open = True
    agent.state.entry_price = 0.2
    agent._exchange_position_side = lambda s: "SHORT"
    agent._reconcile_reduce_order_result = AsyncMock(side_effect=lambda order, **k: order)
    agent._emergency_close_with_evidence = AsyncMock(return_value=False)

    async def book():
        return [dict(o) for o in client.book]

    agent._get_protective_orders = book
    evt = SimpleNamespace(
        event=agent_mod.EventType.REDUCE_PRINCIPAL_OUT, side=SimpleNamespace(value="SHORT"),
        close_ratio=0.5, stop_loss=0.205, close_price=0.2,
    )
    return agent, evt


def test_reduce_keeps_old_stop_until_remainder_stop_acked(tmp_path, monkeypatch):
    c = ReduceBook(positions=[pos(100), pos(50)])
    agent, evt = reduce_agent(tmp_path, c, monkeypatch)
    run(agent._handle_reduce(evt))
    assert c.calls[0] == ("reduce", 0.5, "SHORT")
    assert c.calls[1] == ("place", 0.205, 50.0)
    assert c.calls[2] == ("cancel", 1)
    assert [o["algoId"] for o in c.book] == [2]
    assert claim(tmp_path) is None


def test_reduce_stop_reject_keeps_old_and_does_not_close(tmp_path, monkeypatch):
    c = ReduceBook(positions=[pos(100), pos(50)], place=OrderResult(error="[-2021] Order would immediately trigger."))
    agent, evt = reduce_agent(tmp_path, c, monkeypatch)
    run(agent._handle_reduce(evt))
    assert ("cancel", 1) not in c.calls
    assert [o["algoId"] for o in c.book] == [1]
    agent._emergency_close_with_evidence.assert_not_awaited()


def test_reduce_stop_reject_without_known_stop_closes_via_claim(tmp_path, monkeypatch):
    c = ReduceBook(positions=[pos(100), pos(50)], place=OrderResult(error="[-2021] Order would immediately trigger."))
    c.book = []
    agent, evt = reduce_agent(tmp_path, c, monkeypatch)
    run(agent._handle_reduce(evt))
    agent._emergency_close_with_evidence.assert_awaited_once()


def test_reduce_while_exit_in_flight_sends_and_cancels_nothing(tmp_path, monkeypatch):
    c = ReduceBook(positions=[pos(100)])
    agent, evt = reduce_agent(tmp_path, c, monkeypatch)
    assert sm.begin_exit(tmp_path, SYM, "SHORT", reason="UNPROTECTED", coid="V5U_1")[0]
    run(agent._handle_reduce(evt))
    assert c.calls == []
    assert [o["algoId"] for o in c.book] == [1]


def test_force_close_by_symbol_in_flight_records_no_trade(tmp_path, monkeypatch):
    c = Closer()
    c.get_position = AsyncMock(return_value={"symbol": SYM, "positionAmt": "-100", "entryPrice": "0.2"})
    w = make_writer(tmp_path)
    agent = make_agent(c, w)
    assert sm.begin_exit(tmp_path, SYM, "SHORT", reason="UNPROTECTED", coid="V5U_1")[0]
    assert run(agent._close_position_by_symbol(SYM, reason="CAP_CULL")) is False
    assert c.sent == [] and w._state.trades == []


def test_force_close_by_symbol_sends_on_requested_leg(tmp_path, monkeypatch):
    import engine.live.agent as agent_mod

    monkeypatch.setattr(agent_mod, "_fee_usd_for_order", AsyncMock(return_value=0.0))
    c = Closer()
    c.get_position = AsyncMock(return_value={"symbol": SYM, "positionAmt": "-100", "entryPrice": "0.2"})
    w = make_writer(tmp_path)
    agent = make_agent(c, w)
    assert run(agent._close_position_by_symbol(SYM, reason="CAP_CULL")) is True
    assert [s["ps"] for s in c.sent] == ["SHORT"] and len(w._state.trades) == 1


def test_reverse_close_in_flight_aborts_open_without_cancelling_stops(tmp_path, monkeypatch):
    import engine.live.exchange_position_guard as epg

    c = Closer()
    w = make_writer(tmp_path)
    agent = make_agent(c, w)
    agent._cancel_orders = AsyncMock()
    monkeypatch.setattr(
        epg, "resolve_exchange_position_for_open",
        AsyncMock(return_value=({"positionAmt": "-100", "entryPrice": "0.2"}, "api")),
    )
    assert sm.begin_exit(tmp_path, SYM, "SHORT", reason="UNPROTECTED", coid="V5U_1")[0]
    evt = SimpleNamespace(entry_price=0.2, omega=0.0)
    assert run(agent._phase_exchange_position_guard(evt, evt_side="LONG")) is False
    agent._cancel_orders.assert_not_awaited()
    assert c.sent == []


# --- event-mode close ------------------------------------------------------
def event_world(tmp_path, monkeypatch, *, flat_after: bool):
    import engine.live.event_state as es_mod
    import engine.live.helpers as helpers_mod
    from dashboard.state import EventState

    monkeypatch.setattr(helpers_mod, "_backfill_trade_history_from_exchange", AsyncMock(return_value=0))
    monkeypatch.setattr(es_mod.asyncio, "sleep", AsyncMock())
    c = Closer(status="NEW")
    c.get_position = AsyncMock(return_value=None if flat_after else {"symbol": SYM, "positionAmt": "-100"})
    order: list[str] = []
    orig_close = c.close_position

    async def close(*a, **k):
        order.append("close")
        return await orig_close(*a, **k)

    c.close_position = close
    agent = SimpleNamespace(
        get_status=lambda: {"position_open": True, "position_side": "SHORT", "last_price": 0.2},
        _make_client_order_id=lambda k: "V5C_EVT",
        _cancel_orders=AsyncMock(side_effect=lambda **k: order.append("cancel")),
        trader=MagicMock(_position=None),
        state=SimpleNamespace(position_open=True),
        event_mode="",
        _last_open_client_order_id="",
    )
    w = make_writer(tmp_path)
    w._state.system_start_time = 0.0
    w._state.event_state = None
    w.record_signal = lambda s: None
    ev = EventState(mode="PANIC_EXIT", status="applied", requested_by="system")
    return es_mod, ev, {SYM: agent}, w, c, agent, order


def test_event_close_keeps_stops_until_flat(tmp_path, monkeypatch):
    es_mod, ev, agents, w, c, agent, order = event_world(tmp_path, monkeypatch, flat_after=False)
    run(es_mod.apply_event_state(ev, agents, w, c, False))
    assert order == ["close"]
    assert agent.state.position_open is True


def test_event_close_cancels_leftovers_after_flat(tmp_path, monkeypatch):
    es_mod, ev, agents, w, c, agent, order = event_world(tmp_path, monkeypatch, flat_after=True)
    run(es_mod.apply_event_state(ev, agents, w, c, False))
    assert order == ["close", "cancel"]


def test_event_close_in_flight_sends_and_cancels_nothing(tmp_path, monkeypatch):
    es_mod, ev, agents, w, c, agent, order = event_world(tmp_path, monkeypatch, flat_after=False)
    assert sm.begin_exit(tmp_path, SYM, "SHORT", reason="UNPROTECTED", coid="V5U_1")[0]
    run(es_mod.apply_event_state(ev, agents, w, c, False))
    assert order == []


# --- worker close intents ----------------------------------------------------
def worker_world(tmp_path):
    from engine.live.order_intent import OrderIntentStore
    from engine.live.order_worker import OrderWorker

    store = OrderIntentStore(state_dir=tmp_path)
    it = store.create(
        signal_id="E|TREND_EXIT|ENA", client_order_id="V5C_TREND_1", symbol=SYM, side="SHORT", quantity=0.0,
        origin_engine="TREND", entry_mode="TREND_EXIT",
        evt_snapshot={"intent_kind": "TREND_EXIT", "reduce_only": True},
    )
    c = Closer(status="NEW")
    c.get_position = AsyncMock(return_value=None)
    agent = SimpleNamespace(state_writer=SimpleNamespace(_dir=str(tmp_path)), trader=MagicMock(), state=SimpleNamespace(position_open=True))
    return store, OrderWorker(store, client=c), it, c, agent


def test_worker_close_deferred_while_exit_in_flight(tmp_path):
    store, worker, it, c, agent = worker_world(tmp_path)
    assert sm.begin_exit(tmp_path, SYM, "SHORT", reason="UNPROTECTED", coid="V5U_1")[0]
    out = run(worker.execute_close(it, agent))
    assert c.sent == [] and out.status not in {"ACK", "UNKNOWN", "FAILED"}


def test_worker_close_uses_intent_leg_and_coid(tmp_path):
    store, worker, it, c, agent = worker_world(tmp_path)
    out = run(worker.execute_close(it, agent))
    assert c.sent == [{"kind": "close", "coid": "V5C_TREND_1", "ps": "SHORT", "qty": None}]
    assert out.status == "ACK"


# --- trail replacement keeps take-profit ------------------------------------
def test_trail_retire_keeps_take_profit():
    from engine.live.exec_safety import stops_to_retire_after_ack

    tp = {**OLD, "algoId": 3, "orderType": "TAKE_PROFIT_MARKET"}
    assert [o["algoId"] for o in stops_to_retire_after_ack([OLD, tp], new_order_id=2, keep_take_profit=True)] == [1]
    assert [o["algoId"] for o in stops_to_retire_after_ack([OLD, tp], new_order_id=2)] == [1, 3]


# --- CLI flatten -------------------------------------------------------------
class FlatBook:
    """Account with several legs; a close fills only when ``fills`` says so."""

    def __init__(self, legs, *, fills=True):
        self.legs = [dict(x) for x in legs]
        self.fills = fills
        self.sent: list[tuple] = []
        self.cancelled: list[str] = []

    async def get_positions(self, symbols=None):
        return [dict(x) for x in self.legs if not symbols or x["symbol"] in symbols]

    async def close_position(self, symbol, *, client_order_id="", position_side="", quantity=None):
        self.sent.append((symbol, position_side, client_order_id))
        def leg(x):
            ps = x["positionSide"]
            return ps if ps != "BOTH" else ("LONG" if float(x["positionAmt"]) > 0 else "SHORT")

        if self.fills:
            self.legs = [x for x in self.legs if not (x["symbol"] == symbol and leg(x) == position_side)]
        return OrderResult(order_id=9, status="FILLED" if self.fills else "NEW", client_order_id=client_order_id)

    async def query_order(self, symbol, *, client_order_id="", order_id=None):
        return {"status": "FILLED" if self.fills else "NEW"}

    async def cancel_all_orders(self, symbol):
        self.cancelled.append(symbol)
        return {}


LEGS = [
    {"symbol": "AUSDT", "positionAmt": "5", "positionSide": "LONG"},
    {"symbol": "AUSDT", "positionAmt": "-3", "positionSide": "SHORT"},
    {"symbol": "BUSDT", "positionAmt": "-7", "positionSide": "BOTH"},
]


def test_cli_flatten_claims_each_leg_once_and_cancels_after_flat(tmp_path):
    from engine.live.cli import _flatten_with_claims

    book = FlatBook(LEGS)
    out = run(_flatten_with_claims(book, tmp_path, symbols=None, poll_s=0))
    assert sorted((s, ps) for s, ps, _ in book.sent) == [("AUSDT", "LONG"), ("AUSDT", "SHORT"), ("BUSDT", "SHORT")]
    assert all(c.startswith("V5C_") for _, _, c in book.sent)
    assert sorted(book.cancelled) == ["AUSDT", "BUSDT"] and out["remaining"] == []


def test_cli_flatten_keeps_protection_while_not_flat(tmp_path):
    from engine.live.cli import _flatten_with_claims

    book = FlatBook(LEGS, fills=False)
    out = run(_flatten_with_claims(book, tmp_path, symbols=["AUSDT"], settle_polls=3, poll_s=0))
    assert len(book.sent) == 2 and book.cancelled == []
    assert {(s, sd) for s, sd, _ in out["remaining"]} == {("AUSDT", "LONG"), ("AUSDT", "SHORT")}
    again = run(_flatten_with_claims(book, tmp_path, symbols=["AUSDT"], settle_polls=1, poll_s=0))
    assert len(book.sent) == 2 and {x[2] for x in again["skipped"]} == {"DEDUPED"}


def test_cli_flatten_skips_leg_owned_by_engine_exit(tmp_path):
    from engine.live.cli import _flatten_with_claims

    assert sm.begin_exit(tmp_path, "BUSDT", "SHORT", reason="UNPROTECTED", coid="V5U_1")[0]
    book = FlatBook([LEGS[2]])
    out = run(_flatten_with_claims(book, tmp_path, symbols=None, settle_polls=1, poll_s=0))
    assert book.sent == [] and book.cancelled == [] and out["skipped"][0][2] == "DEDUPED"
