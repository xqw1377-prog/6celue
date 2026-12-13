"""Reservation -> position risk handover against a mock exchange.

Exercises the real V5TradingAgent submit path, the panel (event) entry path and
the reconciler. Invariant under test: between admission and a confirmed flat
book, the risk is owned by a reservation, a position row, or both - never
neither - and a realized stop never creates headroom out of thin air.
"""
from __future__ import annotations

import asyncio
import json
import threading
import time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from engine.live import portfolio_risk_budget as prb
from exchange.binance_client import BinanceApiError, OrderResult

ROOT = Path(__file__).resolve().parents[1]
SYM = "ENAUSDT"


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    prb.reset_for_tests()
    monkeypatch.setenv("V5_KILL_SWITCH_MAX_DRAWDOWN_PCT", "0.25")
    monkeypatch.setenv("V5_RISK_RECONCILE_MIN_AGE_S", "0")
    monkeypatch.setattr(prb, "_intent_inflight", lambda sym, now: False)
    yield
    prb.reset_for_tests()


class FakeExchange:
    def __init__(self, *, place_result=None, query=None):
        self.place_calls = 0
        self.query_calls = 0
        self.place_result = place_result
        self.query = query
        self.hedge_mode = True
        self.history: list[dict] = []
        self.trades: list[dict] = []

    async def get_all_orders(self, symbol, limit=20, *, start_time_ms=None):
        return [o for o in self.history if o.get("symbol", symbol) == symbol]

    async def get_user_trades(self, symbol, limit=20, *, start_time_ms=None, end_time_ms=None, from_id=None):
        return [t for t in self.trades if t["symbol"] == symbol and (start_time_ms is None or t["time"] >= start_time_ms)]

    async def place_market_order(self, symbol, side, qty, *, position_side="", client_order_id=""):
        self.place_calls += 1
        r = self.place_result
        return r(symbol, side, qty, client_order_id) if callable(r) else r

    async def query_order(self, symbol, *, order_id=None, client_order_id=""):
        self.query_calls += 1
        q = self.query
        if isinstance(q, Exception):
            raise q
        return q(client_order_id) if callable(q) else dict(q)

    async def get_exchange_info(self, symbol):
        return {
            "filters": [
                {"filterType": "LOT_SIZE", "stepSize": "1", "minQty": "1"},
                {"filterType": "MIN_NOTIONAL", "notional": "5"},
            ]
        }

    async def get_position_mode(self):
        return True


def make_writer(tmp_path, *, equity=300.0, peak=300.0):
    (tmp_path / "equity_hwm.json").write_text(json.dumps({"peak_equity": peak, "updated_ts": 1.0}), encoding="utf-8")
    now = time.time()
    st = SimpleNamespace(
        positions_book_status="AUTHORITATIVE",
        positions_book_ts=now,
        balance=SimpleNamespace(total_balance=equity, unrealized_pnl=0.0, sync_ok=True, timestamp=now),
        exchange_positions={},
        trades=[],
        agents={},
    )
    w = SimpleNamespace(_state=st, _dir=str(tmp_path))
    w.record_trade = lambda t: st.trades.append(t)
    w.flush = lambda: None
    return w


def live_pos(side, qty, mark):
    return {
        "symbol": SYM, "side": side, "quantity": qty, "entry_price": mark,
        "mark_price": mark, "isolated_margin": 0.0, "margin_type": "cross", "update_time": 0,
    }


def algo_stop(side, trigger, qty, algo_id=11):
    return {
        "symbol": SYM, "algoId": algo_id, "orderType": "STOP_MARKET",
        "side": "BUY" if side == "SHORT" else "SELL", "positionSide": side,
        "closePosition": False, "triggerPrice": trigger, "quantity": qty,
        "workingType": "CONTRACT_PRICE",
    }


def doc(tmp_path):
    p = tmp_path / prb.LEDGER_NAME
    return json.loads(p.read_text(encoding="utf-8")) if p.exists() else {"reservations": {}, "positions": {}}


def owned(tmp_path, side="SHORT"):
    """(reserved_usd, row_qty) currently owning SYM:side risk."""
    d = doc(tmp_path)
    res = sum(float(r.get("risk_usd") or 0.0) for r in d["reservations"].values() if r.get("symbol") == SYM)
    row = d.get("positions", {}).get(f"{SYM}|{side}") or {}
    return res, float(row.get("qty") or 0.0)


def make_agent(client, writer):
    from engine.live.agent import V5TradingAgent
    from engine.trader import V4LiveTrader

    trader = V4LiveTrader.from_config(str(ROOT / "config" / "strategies" / "ena02_golden.json"), coin="ENA")
    agent = V5TradingAgent(SYM, trader, client, dry_run=False, state_writer=writer)
    agent._record_open_signal = MagicMock()
    agent._record_execution_event = MagicMock()
    agent._mark_submit_attempt = MagicMock()
    agent._get_symbol_max_qty = AsyncMock(return_value=0.0)
    agent.sync_position_from_exchange = AsyncMock()
    agent._apply_live_fill_price = MagicMock(side_effect=lambda evt, fill_price, evt_side: fill_price or 0.2)
    agent.trader.abort_open = MagicMock()
    agent.trader.set_actual_leverage = MagicMock()
    agent.state.last_price = 0.2
    agent._open_intent_coid = "V5O_ENA_T1"
    return agent


def evt():
    return SimpleNamespace(entry_price=0.2, stop_loss=0.202, engine_source="MR", risk_distance=0.002)


def admit_for(writer, tmp_path, key="PENDING|ENA|1", qty=100.0, entry=0.2, stop=0.202, allowed=1.0):
    planned = prb.planned_risk_usd(entry, stop, qty)
    ok, why, _ = prb.admit_new_risk(
        key=key, symbol=SYM, side="SHORT", engine="MR", planned_risk=planned,
        state_writer=writer, state_dir=tmp_path, qty=qty, entry=entry, stop=stop, allowed=allowed,
    )
    assert ok, why
    return key


def execute(agent, key, qty=100.0):
    ctx = {"side": "SELL", "position_side": "SHORT", "quantity": qty, "risk_key": key, "risk_budget_usd": 1.0}
    return asyncio.run(agent._phase_open_execute_market(evt(), evt_side="SHORT", ctx=ctx))


# 1 ---------------------------------------------------------------------------
def test_two_candidates_race_for_last_headroom_only_one_reserves(tmp_path, monkeypatch):
    monkeypatch.setenv("V5_RISK_HEADROOM_SIZE_GATE", "1")
    w = make_writer(tmp_path)  # kill 225, buffer 1.5 -> headroom 73.5
    barrier = threading.Barrier(8)
    results: list[tuple[bool, str]] = []

    def worker(i):
        barrier.wait()
        ok, why, _ = prb.admit_new_risk(
            key=f"PENDING|C{i}", symbol=f"C{i}USDT", side="SHORT", engine="MR",
            planned_risk=50.0, state_writer=w, state_dir=tmp_path,
        )
        results.append((ok, why))

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sum(1 for ok, _ in results if ok) == 1
    assert all(why.startswith("PortfolioHeadroom") for ok, why in results if not ok)
    assert len(doc(tmp_path)["reservations"]) == 1


# 2 ---------------------------------------------------------------------------
def test_reservation_persist_failure_means_zero_exchange_calls(tmp_path, monkeypatch):
    w = make_writer(tmp_path)
    key = admit_for(w, tmp_path)
    client = FakeExchange(place_result=OrderResult(status="FILLED", executed_qty=100, avg_price=0.2))
    agent = make_agent(client, w)

    def boom(*_a, **_k):
        raise OSError("disk full")

    monkeypatch.setattr(prb, "_save", boom)
    assert execute(agent, key) is None
    assert client.place_calls == 0
    reason = agent._record_open_signal.call_args.args[2]
    assert reason == "RiskBudget:LEDGER_WRITE_FAILED"

    # Panel path: an unpersisted admission never reaches the order call either.
    ok, why, _ = prb.admit_new_risk(
        key="V5E_X", symbol=SYM, side="SHORT", engine="EVENT", planned_risk=0.5,
        state_writer=w, state_dir=tmp_path,
    )
    assert not ok and why == "RiskBudget:LEDGER_WRITE_FAILED"


# 3 ---------------------------------------------------------------------------
def test_submit_timeout_with_flat_book_keeps_reservation(tmp_path, monkeypatch):
    import engine.live.agent as agent_mod

    monkeypatch.setattr(agent_mod, "reconcile_market_open_order", AsyncMock(return_value=None))
    w = make_writer(tmp_path)
    key = admit_for(w, tmp_path)
    client = FakeExchange(place_result=OrderResult(error="ReadTimeout: request timed out"))
    agent = make_agent(client, w)
    assert execute(agent, key) is None
    assert client.place_calls == 1
    r = doc(tmp_path)["reservations"]["V5O_ENA_T1"]
    assert r["status"] == prb.ST_UNKNOWN

    t0 = time.time()
    for k in range(1, 6):  # the book stays flat for a long time
        w._state.positions_book_ts = t0 + 300 * k
        w._state.balance.timestamp = t0 + 300 * k
        prb.sync_risk_book(w, tmp_path, open_orders=[], algo_orders=[], hedge=True, now=t0 + 300 * k)
    assert "V5O_ENA_T1" in doc(tmp_path)["reservations"]

    # Exchange still has the order working -> keep.
    client.query = {"status": "NEW", "executedQty": "0", "avgPrice": "0"}
    asyncio.run(prb.reconcile_reservations(client, tmp_path, state_writer=w, now=t0 + 1600))
    assert "V5O_ENA_T1" in doc(tmp_path)["reservations"]
    # Query itself fails -> keep.
    client.query = RuntimeError("network down")
    asyncio.run(prb.reconcile_reservations(client, tmp_path, state_writer=w, now=t0 + 1700))
    assert "V5O_ENA_T1" in doc(tmp_path)["reservations"]

    client.query = BinanceApiError(-2013, "Order does not exist.")
    w._state.positions_book_ts = t0 + 1800
    # Not found, but an opening fill on this side that no known order explains -> keep.
    client.trades = [{"symbol": SYM, "side": "SELL", "positionSide": "SHORT", "qty": "100", "orderId": 555,
                      "time": int((t0 + 5) * 1000)}]
    for k in range(3):
        asyncio.run(prb.reconcile_reservations(client, tmp_path, state_writer=w, now=t0 + 1800 + k))
    r = doc(tmp_path)["reservations"]["V5O_ENA_T1"]
    assert "UNATTRIBUTED_FILL" in r["evidence"]["open"]
    # Fill explained by another known order, but the account grew beyond what the ledger owns -> keep.
    client.history = [{"symbol": SYM, "orderId": 555, "clientOrderId": "other"}]
    w._state.exchange_positions = {"E": live_pos("SHORT", 100.0, 0.2)}
    asyncio.run(prb.reconcile_reservations(client, tmp_path, state_writer=w, now=t0 + 1810))
    assert "POSITION_UNEXPLAINED" in doc(tmp_path)["reservations"]["V5O_ENA_T1"]["evidence"]["open"]
    # Every check closed (and a prior miss on record) -> released.
    client.trades = []
    w._state.exchange_positions = {}
    asyncio.run(prb.reconcile_reservations(client, tmp_path, state_writer=w, now=t0 + 1820))
    assert "V5O_ENA_T1" not in doc(tmp_path)["reservations"]


def test_timeout_then_not_found_past_grace_then_late_fill_never_releases_early(tmp_path, monkeypatch):
    import engine.live.agent as agent_mod

    monkeypatch.setattr(agent_mod, "reconcile_market_open_order", AsyncMock(return_value=None))
    w = make_writer(tmp_path)
    key = admit_for(w, tmp_path)
    client = FakeExchange(place_result=OrderResult(error="ReadTimeout: request timed out"))
    agent = make_agent(client, w)
    execute(agent, key)
    t0 = doc(tmp_path)["reservations"]["V5O_ENA_T1"]["submitted"]
    client.query = BinanceApiError(-2013, "Order does not exist.")
    for dt in (30, 150, 300, 600):  # well past the 120 s settle grace, inside the evidence window
        w._state.positions_book_ts = t0 + dt
        asyncio.run(prb.reconcile_reservations(client, tmp_path, state_writer=w, now=t0 + dt))
        prb.sync_risk_book(w, tmp_path, open_orders=[], algo_orders=[], hedge=True, now=t0 + dt)
        res, row = owned(tmp_path)
        assert res > 0 and row == 0.0, dt
    # The order surfaces late, filled.
    client.query = {"status": "FILLED", "executedQty": "100", "avgPrice": "0.2"}
    asyncio.run(prb.reconcile_reservations(client, tmp_path, state_writer=w, now=t0 + 700))
    assert owned(tmp_path) == (0.0, 100.0)


def test_revoked_reservation_cannot_be_submitted(tmp_path):
    w = make_writer(tmp_path)
    key = admit_for(w, tmp_path)
    t0 = doc(tmp_path)["reservations"][key]["created"]
    out = prb.sync_risk_book(w, tmp_path, open_orders=[], algo_orders=[], hedge=True, now=t0 + 500)
    assert out["released"] == [f"{key}:NEVER_SUBMITTED"]
    client = FakeExchange(place_result=OrderResult(status="FILLED", executed_qty=100, avg_price=0.2))
    agent = make_agent(client, w)
    assert execute(agent, key) is None
    assert client.place_calls == 0
    assert agent._record_open_signal.call_args.args[2] == "RiskBudget:LEDGER_WRITE_FAILED"


def test_later_reject_does_not_settle_earlier_ambiguous_submit(tmp_path, monkeypatch):
    import engine.live.agent as agent_mod

    monkeypatch.setattr(agent_mod, "reconcile_market_open_order", AsyncMock(return_value=None))
    w = make_writer(tmp_path)
    key = admit_for(w, tmp_path)
    results = iter([OrderResult(error="[-4061] timeout while routing"), OrderResult(error="[-2019] Margin is insufficient.")])
    client = FakeExchange(place_result=lambda *a: next(results))
    agent = make_agent(client, w)
    agent._exchange_position_side = lambda s: "SHORT"
    execute(agent, key)
    assert client.place_calls == 2
    assert doc(tmp_path)["reservations"]["V5O_ENA_T1"]["status"] == prb.ST_UNKNOWN


# 4 ---------------------------------------------------------------------------
def test_fill_with_confirmed_stop_but_unbooked_keeps_reservation(tmp_path):
    w = make_writer(tmp_path)
    key = admit_for(w, tmp_path)
    client = FakeExchange(place_result=OrderResult(order_id=7, status="NEW", executed_qty=0.0, client_order_id="V5O_ENA_T1"))
    agent = make_agent(client, w)
    assert execute(agent, key) is not None
    res0, row0 = owned(tmp_path)
    assert res0 > 0 and row0 == 0.0

    # Exchange book now shows the position with a confirmed stop.
    w._state.exchange_positions = {"E": live_pos("SHORT", 100.0, 0.2)}
    w._state.positions_book_ts = time.time() + 2
    prb.sync_risk_book(w, tmp_path, open_orders=[], algo_orders=[algo_stop("SHORT", 0.202, 100.0)], hedge=True)
    res1, _ = owned(tmp_path)
    assert res1 == pytest.approx(res0)
    v = prb.compute_headroom(w, tmp_path)
    assert v.reserved == pytest.approx(res0) and v.book_loss > 0  # conservatively counted twice

    client.query = {"status": "FILLED", "executedQty": "100", "avgPrice": "0.2"}
    asyncio.run(prb.reconcile_reservations(client, tmp_path))
    res2, row2 = owned(tmp_path)
    assert res2 == 0.0 and row2 == 100.0


# 5 ---------------------------------------------------------------------------
def test_partial_fill_restart_and_panel_follow_same_contract(tmp_path):
    w = make_writer(tmp_path)
    key = admit_for(w, tmp_path)
    client = FakeExchange(
        place_result=OrderResult(order_id=7, status="PARTIALLY_FILLED", executed_qty=40.0, avg_price=0.2, client_order_id="V5O_ENA_T1")
    )
    agent = make_agent(client, w)
    planned = doc(tmp_path)["reservations"][key]["risk_usd"]
    assert execute(agent, key) is not None
    res, row = owned(tmp_path)
    assert row == 40.0 and res == pytest.approx(planned * 0.6)

    # Restart: in-memory state gone, ledger survives; the same fill reported again is not double-booked.
    prb.reset_for_tests()
    client.query = {"status": "PARTIALLY_FILLED", "executedQty": "40", "avgPrice": "0.2"}
    asyncio.run(prb.reconcile_reservations(client, tmp_path))
    assert owned(tmp_path) == (pytest.approx(planned * 0.6), 40.0)
    client.query = {"status": "FILLED", "executedQty": "100", "avgPrice": "0.2"}
    asyncio.run(prb.reconcile_reservations(client, tmp_path))
    assert owned(tmp_path) == (0.0, 100.0)

    # Panel entry, separate account dir: same admission, same partial accounting.
    from engine.live.event_state import _event_entry_after_submit, _event_entry_plan

    pdir = tmp_path / "panel"
    pdir.mkdir()
    pw = make_writer(pdir)
    plan = asyncio.run(
        _event_entry_plan(FakeExchange(), pw, pdir, symbol=SYM, position_side="SHORT", last_price=0.2, open_coid="V5E_1")
    )
    assert plan["ok"], plan
    r = doc(pdir)["reservations"]["V5E_1"]
    assert r["status"] == prb.ST_SUBMITTED and r["engine"] == "EVENT"
    assert plan["planned"] <= plan["allowed"] + 1e-9
    half = plan["qty"] // 2
    out = _event_entry_after_submit(
        pdir, "V5E_1", OrderResult(status="PARTIALLY_FILLED", executed_qty=half, avg_price=0.2),
        last_price=0.2, position_side="SHORT",
    )
    assert out["ok"] and not out["over_budget"]
    res_p, row_p = owned(pdir)
    assert row_p == half and res_p == pytest.approx(plan["planned"] * (1 - half / plan["qty"]))

    # Fill far from plan: actual risk is recomputed from the fill and exceeds the allowance.
    out2 = _event_entry_after_submit(
        pdir, "V5E_1", OrderResult(status="FILLED", executed_qty=plan["qty"], avg_price=2.5),
        last_price=0.2, position_side="SHORT",
    )
    assert out2["ok"] and out2["over_budget"] and out2["actual_risk"] > plan["allowed"]
    assert "V5E_1" not in doc(pdir)["reservations"]
    pw._state.exchange_positions = {"E": live_pos("SHORT", plan["qty"], 2.5)}
    prb.note_book_stops(pw, [], [algo_stop("SHORT", out2["stop"], plan["qty"])], hedge=True)
    assert "BREACH_OPEN" in prb.compute_headroom(pw, pdir).block_reason()


def test_panel_entry_refused_when_protection_unconfirmed(tmp_path):
    from engine.live.event_state import _event_entry_plan

    w = make_writer(tmp_path)
    w._state.exchange_positions = {"X": dict(live_pos("SHORT", 10.0, 1.0), symbol="XUSDT")}
    prb.note_book_stops(w, [], None, hedge=True)
    plan = asyncio.run(
        _event_entry_plan(FakeExchange(), w, tmp_path, symbol=SYM, position_side="SHORT", last_price=0.2, open_coid="V5E_2")
    )
    assert not plan["ok"] and "PROTECTION_UNCONFIRMED" in plan["why"]
    assert "V5E_2" not in doc(tmp_path)["reservations"]


# 6 ---------------------------------------------------------------------------
@pytest.mark.parametrize("order", ["book_first", "balance_first"])
def test_stop_realization_never_creates_headroom(tmp_path, order):
    t0 = time.time()
    w = make_writer(tmp_path, equity=280.0, peak=300.0)
    w._state.exchange_positions = {"E": live_pos("SHORT", 100.0, 0.2)}
    stops = [algo_stop("SHORT", 0.21, 100.0)]
    prb.sync_risk_book(w, tmp_path, open_orders=[], algo_orders=stops, hedge=True, now=t0)
    prb.note_book_stops(w, [], stops, hedge=True, now=t0)
    h0 = prb.compute_headroom(w, tmp_path, now=t0)
    assert h0.ok and not h0.block_reason()
    loss = h0.book_loss  # mark->stop + exit costs
    seen = [h0.headroom]
    ex = FakeExchange()
    ex.trades = [{"symbol": SYM, "side": "BUY", "positionSide": "SHORT", "qty": "100", "orderId": 77,
                  "time": int((t0 + 4) * 1000), "realizedPnl": "-1.0", "commission": "0.0105"}]

    def step(dt, *, flat=None, equity=None):
        if flat:
            w._state.exchange_positions = {}
        if equity is not None:
            w._state.balance.total_balance = equity
            w._state.balance.timestamp = t0 + dt
        w._state.positions_book_ts = t0 + dt
        asyncio.run(prb.collect_close_evidence(ex, tmp_path, now=t0 + dt))
        prb.sync_risk_book(w, tmp_path, open_orders=[], algo_orders=[], hedge=True, now=t0 + dt)
        seen.append(prb.compute_headroom(w, tmp_path, now=t0 + dt).headroom)

    if order == "book_first":
        step(5, flat=True)
        step(10)
        step(15, equity=280.0 - loss)
        step(20)
    else:
        w._state.balance.total_balance = 280.0 - loss
        w._state.balance.timestamp = t0 + 5
        w._state.positions_book_ts = t0 + 5
        prb.sync_risk_book(w, tmp_path, open_orders=[], algo_orders=stops, hedge=True, now=t0 + 5)
        seen.append(prb.compute_headroom(w, tmp_path, now=t0 + 5).headroom)
        step(10, flat=True)
        step(15, equity=280.0 - loss)
        step(20, equity=280.0 - loss)

    assert f"{SYM}|SHORT" not in doc(tmp_path)["positions"]
    assert max(seen) <= h0.headroom + 1e-9
    assert seen[-1] == pytest.approx(h0.headroom)
