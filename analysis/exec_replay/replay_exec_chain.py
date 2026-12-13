"""Execution-chain replay acceptance (offline; no network, no live state).

Part A: the 2026-10-16 stop fills (AAVE / ETH / SOL) from real exchange records,
fed through the protection state machine.
Part B: every closed lifecycle in ``state_live/trades.jsonl`` through the risk
ledger and exit claim, clean and with injected faults.

Usage: python analysis/exec_replay/replay_exec_chain.py [--limit N] [--out PATH]
"""
from __future__ import annotations

import os
import sys
import tempfile
from pathlib import Path

if __name__ == "__main__":
    _SANDBOX = Path(tempfile.mkdtemp(prefix="v5_exec_replay_"))
    os.environ["V5_STATE_DIR"] = str(_SANDBOX / "state")
    os.environ["DASHBOARD_STATE_DIR"] = str(_SANDBOX / "state")

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import argparse  # noqa: E402
import asyncio  # noqa: E402
import json  # noqa: E402
import logging  # noqa: E402
import shutil  # noqa: E402
import time  # noqa: E402
from collections import Counter  # noqa: E402
from types import SimpleNamespace  # noqa: E402
from typing import Any  # noqa: E402

from engine.live import portfolio_risk_budget as prb  # noqa: E402
from engine.live import protection_sm as psm  # noqa: E402

FIXTURES = ROOT / "analysis" / "exec_replay" / "fixtures_20261016_stop_fills.json"
TRADES = ROOT / "state_live" / "trades.jsonl"


class NotFound(Exception):
    code = -2013


class Timeout(Exception):
    code = None


def _f(v: Any) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def make_writer(state_dir: Path, *, t: float, positions=None, equity: float = 1_000_000.0):
    (state_dir / "equity_hwm.json").write_text(json.dumps({"peak_equity": equity, "updated_ts": 1.0}), encoding="utf-8")
    st = SimpleNamespace(
        positions_book_status="AUTHORITATIVE",
        positions_book_ts=t,
        balance=SimpleNamespace(total_balance=equity, unrealized_pnl=0.0, sync_ok=True, timestamp=t),
        exchange_positions=dict(positions or {}),
        trades=[],
        agents={},
    )
    return SimpleNamespace(_state=st, _dir=str(state_dir))


def book_pos(sym: str, side: str, qty: float, mark: float, entry: float | None = None) -> dict[str, Any]:
    return {"symbol": sym, "side": side, "quantity": qty, "entry_price": entry or mark, "mark_price": mark,
            "isolated_margin": 0.0, "margin_type": "cross", "update_time": 0}


def set_book(w, t: float, positions: dict[str, Any]) -> None:
    w._state.exchange_positions = dict(positions)
    w._state.positions_book_ts = t


class SimExchange:
    """In-memory exchange for one symbol. Every order that reaches it is recorded."""

    hedge_mode = True

    def __init__(self, symbol: str, side: str):
        self.symbol = symbol
        self.side = side
        self.leg = 0.0
        self.orders: dict[str, dict[str, Any]] = {}
        self.algos: dict[int, dict[str, Any]] = {}
        self.trades: list[dict[str, Any]] = []
        self.sent: list[dict[str, Any]] = []
        self.close_plan: dict[str, Any] = {}
        self.trades_fail = False
        self._oid = 1000

    def _next(self) -> int:
        self._oid += 1
        return self._oid

    def add_order(self, coid: str, *, side: str, qty: float, price: float, status: str, t: float, executed: float | None = None):
        oid = self._next()
        o = {"symbol": self.symbol, "orderId": oid, "clientOrderId": coid, "side": side, "positionSide": self.side,
             "origQty": str(qty), "executedQty": str(qty if executed is None else executed), "avgPrice": str(price),
             "status": status, "updateTime": int(t * 1000)}
        self.orders[coid] = o
        return o

    def add_fill(self, order: dict[str, Any], qty: float, price: float, t: float, *, pnl: float = 0.0, fee: float = 0.0):
        self.trades.append({"symbol": self.symbol, "orderId": order["orderId"], "side": order["side"],
                            "positionSide": self.side, "qty": qty, "price": price, "time": int(t * 1000),
                            "realizedPnl": pnl, "commission": fee})

    async def get_positions(self, symbols=None):
        if self.leg <= 0:
            return []
        amt = self.leg if self.side == "LONG" else -self.leg
        return [{"symbol": self.symbol, "positionSide": self.side, "positionAmt": str(amt)}]

    async def close_position(self, symbol, *, client_order_id="", position_side="", quantity=None):
        self.sent.append({"kind": "close", "coid": client_order_id, "side": position_side, "qty": quantity})
        if self.leg <= 0:
            return None
        plan = self.close_plan
        q = min(self.leg, float(quantity)) if quantity else self.leg
        close_side = "SELL" if self.side == "LONG" else "BUY"
        o = self.add_order(client_order_id, side=close_side, qty=q, price=plan["price"],
                           status="FILLED" if plan.get("fill_now", True) else "NEW", t=plan["t"],
                           executed=q if plan.get("fill_now", True) else 0.0)
        if plan.get("fill_now", True):
            self.fill_close(client_order_id)
        if plan.get("raise_after_accept"):
            raise Timeout("ReadTimeout after submit")
        return SimpleNamespace(error=None, status=o["status"], order_id=o["orderId"], client_order_id=client_order_id)

    def fill_close(self, coid: str) -> None:
        o = self.orders[coid]
        plan = self.close_plan
        q = _f(o["origQty"])
        o["status"] = "FILLED"
        o["executedQty"] = str(q)
        for part, frac in enumerate(plan.get("split", [1.0])):
            self.add_fill(o, q * frac, plan["price"], plan["t"] + part * 0.2,
                          pnl=plan["pnl"] * frac, fee=plan["fee"] * frac)
        self.leg = max(0.0, self.leg - q)

    async def reduce_position(self, symbol, reduce_ratio, *, client_order_id="", position_side=""):
        self.sent.append({"kind": "reduce", "coid": client_order_id, "side": position_side, "ratio": reduce_ratio})
        raise AssertionError("reduce not expected in replay")

    async def query_order(self, symbol, order_id=None, client_order_id=""):
        if client_order_id and client_order_id in self.orders:
            return dict(self.orders[client_order_id])
        for o in self.orders.values():
            if order_id is not None and int(o["orderId"]) == int(order_id):
                return dict(o)
        raise NotFound(f"[-2013] Order does not exist. {client_order_id or order_id}")

    async def query_algo_order(self, algo_id=None, client_algo_id=""):
        for a in self.algos.values():
            if (algo_id is not None and int(a["algoId"]) == int(algo_id)) or (client_algo_id and a.get("clientAlgoId") == client_algo_id):
                return dict(a)
        raise NotFound("[-2013] algo not found")

    async def get_all_orders(self, symbol, limit=200, start_time_ms=None):
        return [dict(o) for o in self.orders.values() if start_time_ms is None or o["updateTime"] >= start_time_ms]

    async def get_user_trades(self, symbol, limit=500, *, start_time_ms=None, end_time_ms=None, from_id=None):
        if self.trades_fail:
            raise Timeout("trades timeout")
        return [dict(t) for t in self.trades if t["symbol"] == symbol and (start_time_ms is None or t["time"] >= start_time_ms)]


def _check(results: list[str], cond: bool, label: str) -> None:
    if not cond:
        results.append(label)


# --------------------------------------------------------------------------
# Part A: real stop fills
# --------------------------------------------------------------------------
def _fixture_exchange(case: dict[str, Any], *, algo_status: str | None = None, order_status: str | None = None, fail_query=False):
    ex = SimExchange(case["symbol"], case["side"])
    a = dict(case["algo"])
    o = dict(case["order"])
    if algo_status is not None:
        a["algoStatus"] = algo_status
        if algo_status in {"CANCELED", "EXPIRED"}:
            a["actualOrderId"] = ""
    if order_status is not None:
        o["status"] = order_status
    ex.algos[int(a["algoId"])] = a
    ex.orders[str(o.get("clientOrderId") or o["orderId"])] = o
    if fail_query:
        async def boom(*_a, **_k):
            raise Timeout("query timeout")
        ex.query_algo_order = boom  # type: ignore[assignment]
    return ex


def _working_algo(case: dict[str, Any]) -> dict[str, Any]:
    a = dict(case["algo"])
    a["algoStatus"] = "NEW"
    a.pop("actualOrderId", None)
    return a


def replay_incident(case: dict[str, Any], variant: str, root: Path) -> dict[str, Any]:
    d = root / f"A_{case['symbol']}_{variant}"
    d.mkdir(parents=True, exist_ok=True)
    sym, sd = case["symbol"], case["side"]
    qty = _f(case["algo"]["quantity"])
    trig = _f(case["algo"]["triggerPrice"])
    t_fill = _f(case["order"]["updateTime"]) / 1000.0
    t_flag = _f(case["unprotected_ts"])
    t0 = _f(case["algo"]["createTime"]) / 1000.0 + 5
    mark0 = trig * (1.01 if sd == "LONG" else 0.99)
    w = make_writer(d, t=t0, positions={"p": book_pos(sym, sd, qty, mark0)})
    fails: list[str] = []
    trace: list[str] = []

    def observe(t, algos):
        w._state.positions_book_ts = t
        out = psm.observe_account(w, d, open_orders=[], algo_orders=algos, hedge=True, now=t)
        rec = psm.state_of(d, sym, sd)
        trace.append(f"observe@{t - t_fill:+.1f}s -> {rec.get('state') or 'CLOSED'}:{rec.get('why', '')}")
        return out

    def gates(tag):
        fl, why = psm.may_flatten_unprotected(d, sym, sd)
        rs, rwhy = psm.may_restore_protection(d, sym, sd)
        trace.append(f"{tag}: may_flatten={fl}({why}) may_restore={rs}({rwhy})")
        return fl, rs

    observe(t0, [_working_algo(case)])
    _check(fails, psm.state_of(d, sym, sd).get("state") == psm.PROTECTED, "baseline not PROTECTED")

    if variant == "stale_book":
        ex = _fixture_exchange(case)
        observe(t_flag, [])
        _check(fails, psm.state_of(d, sym, sd).get("state") == psm.MISSING_UNVERIFIED, "vanished stop not MISSING_UNVERIFIED")
        fl, _ = gates("after vanish")
        _check(fails, not fl, "flatten allowed while unverified")
        asyncio.run(psm.verify_pending(ex, d, now=t_flag + 1))
        rec = psm.state_of(d, sym, sd)
        trace.append(f"verify -> {rec.get('state')}:{rec.get('why')} {rec.get('verify', {}).get('detail')}")
        _check(fails, rec.get("state") == psm.TRIGGERED and rec.get("why") == "STOP_FILLED_AWAIT_FLAT", "verify did not prove stop fill")
        observe(t_flag + 2, [])
        fl, rs = gates("stale book after verify")
        _check(fails, not fl and not rs, "flatten/restore allowed after stop fill")
        set_book(w, t_flag + 5, {})
        observe(t_flag + 5, [])
        expect = psm.FLAT_BY_STOP
    elif variant == "flat_same_pass":
        ex = _fixture_exchange(case)
        set_book(w, t_flag, {})
        observe(t_flag, [])
        _check(fails, psm.state_of(d, sym, sd).get("state") == psm.FLAT_VERIFY, "flat+vanished not FLAT_VERIFY")
        asyncio.run(psm.verify_pending(ex, d, now=t_flag + 1))
        expect = psm.FLAT_BY_STOP
    elif variant == "query_down":
        ex = _fixture_exchange(case, fail_query=True)
        observe(t_flag, [])
        for k in range(3):
            asyncio.run(psm.verify_pending(ex, d, now=t_flag + 1 + k))
            observe(t_flag + 2 + k, [])
        fl, rs = gates("query down x3")
        _check(fails, psm.state_of(d, sym, sd).get("state") == psm.MISSING_UNVERIFIED, "query failure moved state")
        _check(fails, not fl and not rs, "flatten/restore allowed while query down")
        expect = None
    elif variant == "control_cancelled":
        ex = _fixture_exchange(case, algo_status="CANCELED")
        observe(t_flag, [])
        asyncio.run(psm.verify_pending(ex, d, now=t_flag + 1))
        fl, _ = gates("cancelled without fill")
        _check(fails, psm.state_of(d, sym, sd).get("state") == psm.NAKED_CONFIRMED, "cancelled stop not NAKED_CONFIRMED")
        _check(fails, fl, "control: truly naked position not flattenable")
        expect = None
    else:
        raise ValueError(variant)

    closes = psm._load(d)["closes"]
    if expect:
        got = closes[-1]["reason"] if closes else "OPEN"
        trace.append(f"close reason -> {got}")
        _check(fails, got == expect, f"close reason {got} != {expect}")
    _check(fails, not ex.sent, f"orders sent: {ex.sent}")
    return {"case": f"{sym} {sd}", "variant": variant, "ok": not fails, "fails": fails, "trace": trace,
            "sent": len(ex.sent), "flag_lag_s": round(t_flag - t_fill, 1)}


# --------------------------------------------------------------------------
# Part B: trades.jsonl lifecycles
# --------------------------------------------------------------------------
def load_lifecycles(path: Path) -> tuple[list[dict[str, Any]], Counter]:
    skipped: Counter = Counter()
    out: list[dict[str, Any]] = []
    with path.open(encoding="utf-8", errors="replace") as fh:
        rows = [json.loads(line) for line in fh if line.strip()]
    for i, r in enumerate(rows):
        qty = _f(r.get("quantity")) or _f(r.get("open_fill_qty"))
        entry = _f(r.get("open_fill_price")) or _f(r.get("entry_price"))
        exitp = _f(r.get("close_fill_price")) or _f(r.get("exit_price"))
        pnl = _f(r.get("pnl_usd"))
        s = str(r.get("side") or "").upper()
        side = {"BUY": "LONG", "LONG": "LONG", "SELL": "SHORT", "SHORT": "SHORT"}.get(s, "")
        inferred = False
        if not side and entry > 0 and exitp > 0 and exitp != entry and pnl != 0:
            side = "LONG" if (pnl > 0) == (exitp > entry) else "SHORT"
            inferred = True
        if qty <= 0:
            skipped["qty=0"] += 1
            continue
        if entry <= 0 or exitp <= 0:
            skipped["no_price"] += 1
            continue
        if not side:
            skipped["side_unknown"] += 1
            continue
        t_open = _f(r.get("open_fill_ts")) or _f(r.get("opened_at"))
        t_close = _f(r.get("close_fill_ts")) or _f(r.get("closed_at"))
        close_coid = str(r.get("close_client_order_id") or "")
        reason = str(r.get("exit_reason_cn") or "")
        by_stop = close_coid.startswith("V5S_") or ("止损" in reason and "交易所" in reason)
        out.append({
            "idx": i, "symbol": str(r.get("symbol") or "").upper(), "side": side, "side_inferred": inferred,
            "qty": qty, "entry": entry, "exit": exitp, "pnl": pnl, "fee": abs(_f(r.get("fee_usd"))),
            "hold": max(1.0, t_close - t_open) if t_open and t_close else 60.0,
            "open_coid": str(r.get("open_client_order_id") or r.get("client_order_id") or f"V5O_REPLAY_{i}")[:36],
            "close_coid": close_coid, "by_stop": by_stop, "reason": reason,
        })
    return out, skipped


SCENARIOS = ("clean", "submit_timeout_filled", "partial_fill", "close_ambiguous_late_fill",
             "close_ack_working_dedupe", "close_evidence_outage", "never_accepted_2013", "stray_fill_2013")


def _ledger(d: Path) -> dict[str, Any]:
    return prb._load(d)


def run_lifecycle(lc: dict[str, Any], scenario: str, root: Path) -> dict[str, Any]:
    d = root / f"B_{lc['idx']}_{scenario}"
    d.mkdir(parents=True, exist_ok=True)
    prb.reset_for_tests()
    sym, sd, qty = lc["symbol"], lc["side"], lc["qty"]
    entry = lc["entry"]
    stop_px = entry * (0.99 if sd == "LONG" else 1.01)
    rk = f"{sym}|{sd}"
    T = time.time()
    w = make_writer(d, t=T)
    ex = SimExchange(sym, sd)
    fails: list[str] = []
    key = lc["open_coid"]
    open_side = "BUY" if sd == "LONG" else "SELL"
    algo = {"symbol": sym, "algoId": 77, "clientAlgoId": f"V5S_R_{lc['idx']}", "orderType": "STOP_MARKET",
            "side": "SELL" if sd == "LONG" else "BUY", "positionSide": sd, "closePosition": False,
            "triggerPrice": stop_px, "quantity": qty, "workingType": "CONTRACT_PRICE", "algoStatus": "NEW"}
    ex.algos[77] = dict(algo)
    risk = qty * abs(entry - stop_px)

    ok, why, _ = prb.admit_new_risk(key=f"PENDING|{key}", symbol=sym, side=sd, engine="MR", planned_risk=risk,
                                    state_writer=w, state_dir=d, now=T, qty=qty, entry=entry, stop=stop_px, allowed=risk * 2)
    _check(fails, ok, f"admission refused: {why}")
    _check(fails, prb.rekey_reservation(d, f"PENDING|{key}", key), "rekey failed")

    def sync(t, positions, algos=()):
        set_book(w, t, positions)
        w._state.balance.timestamp = t
        return prb.sync_risk_book(w, d, open_orders=[], algo_orders=list(algos), hedge=True, now=t)

    live = {"p": book_pos(sym, sd, qty, entry, entry)}

    # ---- open leg -------------------------------------------------------
    if scenario in {"never_accepted_2013", "stray_fill_2013"}:
        prb.mark_reservation(d, key, prb.ST_UNKNOWN, now=T)
        if scenario == "stray_fill_2013":
            stray = {"orderId": 555, "side": open_side, "status": "FILLED"}
            ex.add_fill(stray, qty, entry, T + 1)
        sync(T + 5, {})
        t = T + 15
        seen = []
        for _ in range(6):
            seen.append(asyncio.run(prb.reconcile_reservations(ex, d, state_writer=w, now=t)))
            sync(t + 1, {})
            alive = key in _ledger(d)["reservations"]
            if t - T < prb.unknown_evidence_s():
                _check(fails, alive, f"released inside evidence window at +{t - T:.0f}s")
            t += 400
        alive = key in _ledger(d)["reservations"]
        if scenario == "never_accepted_2013":
            _check(fails, not alive, f"never-accepted reservation never released: {seen[-1]}")
        else:
            _check(fails, alive, "reservation released despite unattributed opening fill")
        _check(fails, not _ledger(d)["positions"], "position row from an order that never existed")
        _check(fails, not ex.sent, f"orders sent: {ex.sent}")
        return {"ok": not fails, "fails": fails}

    if scenario == "submit_timeout_filled":
        prb.mark_reservation(d, key, prb.ST_UNKNOWN, now=T)
        ex.add_order(key, side=open_side, qty=qty, price=entry, status="FILLED", t=T + 0.5)
        ex.leg = qty
        sync(T + 3, live, [algo])
        doc = _ledger(d)
        _check(fails, key in doc["reservations"] and rk not in doc["positions"], "UNKNOWN order's fill adopted twice")
        asyncio.run(prb.reconcile_reservations(ex, d, state_writer=w, now=T + 12))
    elif scenario == "partial_fill":
        prb.mark_reservation(d, key, prb.ST_SUBMITTED, now=T)
        half = qty / 2.0
        prb.transfer_fill(d, key, filled_qty=half, avg_price=entry, done=False, stop=stop_px, now=T + 1)
        prb.transfer_fill(d, key, filled_qty=half, avg_price=entry, done=False, stop=stop_px, now=T + 1.5)
        ex.leg = half
        sync(T + 3, {"p": book_pos(sym, sd, half, entry, entry)}, [algo])
        ex.add_order(key, side=open_side, qty=qty, price=entry, status="FILLED", t=T + 4)
        ex.leg = qty
        asyncio.run(prb.reconcile_reservations(ex, d, state_writer=w, now=T + 12))
    else:
        prb.mark_reservation(d, key, prb.ST_SUBMITTED, now=T)
        ex.add_order(key, side=open_side, qty=qty, price=entry, status="FILLED", t=T + 0.5)
        ex.leg = qty
        prb.transfer_fill(d, key, filled_qty=qty, avg_price=entry, done=True, stop=stop_px, now=T + 1)
        prb.transfer_fill(d, key, filled_qty=qty, avg_price=entry, done=True, stop=stop_px, now=T + 1.2)

    t = T + 20
    sync(t, live, [algo])
    psm.observe_account(w, d, open_orders=[], algo_orders=[algo], hedge=True, now=t)
    doc = _ledger(d)
    row_q = _f((doc["positions"].get(rk) or {}).get("qty"))
    _check(fails, abs(row_q - qty) <= qty * 1e-9, f"book row qty {row_q} != real {qty}")
    _check(fails, not doc["reservations"], f"reservation left after full fill: {list(doc['reservations'])}")

    # ---- close leg ------------------------------------------------------
    t_close = t + lc["hold"]
    ex.close_plan = {"price": lc["exit"], "pnl": lc["pnl"], "fee": lc["fee"], "t": t_close,
                     "split": [0.6, 0.4] if lc["idx"] % 2 else [1.0]}
    if lc["by_stop"] and scenario == "clean":
        ex.algos[77] = {**algo, "algoStatus": "FINISHED", "actualOrderId": "0"}
        o = ex.add_order(algo["clientAlgoId"] + "_x", side=algo["side"], qty=qty, price=lc["exit"], status="FILLED", t=t_close)
        ex.algos[77]["actualOrderId"] = str(o["orderId"])
        ex.close_plan["split"] = [1.0]
        ex.add_fill(o, qty, lc["exit"], t_close, pnl=lc["pnl"], fee=lc["fee"])
        ex.leg = 0.0
        psm.observe_account(w, d, open_orders=[], algo_orders=[], hedge=True, now=t_close + 1)
        asyncio.run(psm.verify_pending(ex, d, now=t_close + 2))
        fl, _ = psm.may_flatten_unprotected(d, sym, sd)
        _check(fails, not fl, "stop-filled position flattenable")
    else:
        coid = f"V5C_{sym[:10]}_{lc['idx']}"[:36]
        if scenario == "close_ambiguous_late_fill":
            ex.close_plan["fill_now"] = False
            ex.close_plan["raise_after_accept"] = True
        elif scenario == "close_ack_working_dedupe":
            ex.close_plan["fill_now"] = False
        res = asyncio.run(psm.guarded_close(ex, d, sym, sd, reason="REPLAY_EXIT", coid=coid, now=t_close))
        want = {"close_ambiguous_late_fill": "UNKNOWN", "close_ack_working_dedupe": "SENT"}.get(scenario, "DONE")
        _check(fails, res.status == want, f"first close status {res.status} != {want}")
        if scenario in {"close_ambiguous_late_fill", "close_ack_working_dedupe"}:
            again = asyncio.run(psm.guarded_close(ex, d, sym, sd, reason="REPLAY_RETRY", coid=coid + "r", now=t_close + 5))
            _check(fails, again.status == "DEDUPED", f"retry while claim active -> {again.status}")
            fl, _ = psm.may_flatten_unprotected(d, sym, sd)
            _check(fails, not fl, "flatten allowed during exit claim")
            v1 = asyncio.run(psm.verify_exits(ex, d, now=t_close + 30))
            _check(fails, not v1, f"claim ended before TTL: {v1}")
            ex.fill_close(coid)
            v2 = asyncio.run(psm.verify_exits(ex, d, now=t_close + psm.exit_intent_ttl_s() + 1))
            _check(fails, v2.get(rk) == "DONE", f"claim not ended on proof: {v2}")
        _check(fails, len([s for s in ex.sent if s["kind"] == "close"]) == 1, f"close orders sent {len(ex.sent)}")

    if scenario == "close_evidence_outage":
        ex.trades_fail = True
    tb = t_close + 2
    dropped_at = None
    for k in range(8):
        if scenario == "close_evidence_outage" and k == 5:
            ex.trades_fail = False
        tb += 10
        set_book(w, tb, {})
        w._state.balance.timestamp = tb
        live_algos = [a for a in ex.algos.values() if a.get("algoStatus") == "NEW"] if not (lc["by_stop"] and scenario == "clean") else []
        psm.observe_account(w, d, open_orders=[], algo_orders=live_algos, hedge=True, now=tb)
        asyncio.run(psm.verify_pending(ex, d, now=tb))
        asyncio.run(prb.collect_close_evidence(ex, d, now=tb))
        ce = dict((_ledger(d)["positions"].get(rk) or {}).get("close_ev") or {})
        prb.sync_risk_book(w, d, open_orders=[], algo_orders=[], hedge=True, now=tb)
        if rk not in _ledger(d)["positions"]:
            dropped_at = k
            break
    _check(fails, dropped_at is not None, "row never released after real close")
    if dropped_at is not None:
        _check(fails, dropped_at >= 1, "row dropped on first flat snapshot")
        if scenario == "close_evidence_outage":
            _check(fails, dropped_at >= 5, f"row dropped without close fills (pass {dropped_at})")
        _check(fails, abs(_f(ce.get("qty")) - qty) <= qty * 1e-9, f"close evidence qty {ce.get('qty')} != {qty}")
        _check(fails, abs(_f(ce.get("pnl")) - lc["pnl"]) < 1e-6, f"close evidence pnl {ce.get('pnl')} != {lc['pnl']}")
        _check(fails, abs(_f(ce.get("fee")) - lc["fee"]) < 1e-6, f"close evidence fee {ce.get('fee')} != {lc['fee']}")
    doc = _ledger(d)
    _check(fails, not doc["positions"] and not doc["reservations"], "ledger not empty at end")
    closes = psm._load(d)["closes"]
    want_reason = psm.FLAT_BY_STOP if (lc["by_stop"] and scenario == "clean") else psm.FLAT_BY_SYSTEM_EXIT
    got = closes[-1]["reason"] if closes else "OPEN"
    _check(fails, got == want_reason, f"protection close {got} != {want_reason}")
    closes_sent = [s for s in ex.sent if s["kind"] == "close"]
    fills = [x for x in ex.trades if x["side"] != open_side]
    _check(fails, abs(sum(x["qty"] for x in fills) - qty) <= qty * 1e-9, "closing qty != opened qty")
    _check(fails, abs(sum(x["realizedPnl"] for x in fills) - lc["pnl"]) < 1e-9, "pnl mismatch")
    _check(fails, abs(sum(x["commission"] for x in fills) - lc["fee"]) < 1e-9, "fee mismatch")
    return {"ok": not fails, "fails": fails, "close_orders": len(closes_sent), "dropped_pass": dropped_at}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--out", default=str(ROOT / "analysis" / "exec_replay" / "report_exec_replay.json"))
    args = ap.parse_args()
    logging.disable(logging.WARNING)
    prb._intent_inflight = lambda sym, now: False  # type: ignore[assignment]
    root = _SANDBOX / "runs"
    root.mkdir(parents=True, exist_ok=True)
    live_before = {p.name: p.stat().st_mtime for p in (ROOT / "state_live").glob("*risk*")} if (ROOT / "state_live").exists() else {}

    fx = json.loads(FIXTURES.read_text(encoding="utf-8"))
    part_a = [replay_incident(c, v, root) for c in fx["cases"]
              for v in ("stale_book", "flat_same_pass", "query_down", "control_cancelled")]

    lcs, skipped = load_lifecycles(TRADES)
    if args.limit:
        lcs = lcs[: args.limit]
    t0 = time.time()
    part_b: dict[str, Counter] = {s: Counter() for s in SCENARIOS}
    fail_examples: dict[str, list[Any]] = {s: [] for s in SCENARIOS}
    for lc in lcs:
        for s in SCENARIOS:
            r = run_lifecycle(lc, s, root)
            part_b[s]["ok" if r["ok"] else "fail"] += 1
            if not r["ok"] and len(fail_examples[s]) < 5:
                fail_examples[s].append({"idx": lc["idx"], "symbol": lc["symbol"], "side": lc["side"], "fails": r["fails"]})
        shutil.rmtree(root, ignore_errors=True)
        root.mkdir(parents=True, exist_ok=True)
    live_after = {p.name: p.stat().st_mtime for p in (ROOT / "state_live").glob("*risk*")} if (ROOT / "state_live").exists() else {}

    report = {
        "generated": time.time(),
        "sandbox": str(_SANDBOX),
        "part_a": part_a,
        "part_b": {
            "lifecycles": len(lcs),
            "skipped": dict(skipped),
            "side_inferred": sum(1 for x in lcs if x["side_inferred"]),
            "by_stop": sum(1 for x in lcs if x["by_stop"]),
            "symbols": len({x["symbol"] for x in lcs}),
            "results": {s: dict(c) for s, c in part_b.items()},
            "fail_examples": {s: v for s, v in fail_examples.items() if v},
            "elapsed_s": round(time.time() - t0, 1),
        },
        "live_risk_files_untouched": live_before == live_after,
    }
    Path(args.out).write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    a_ok = all(x["ok"] for x in part_a)
    b_ok = all(c.get("fail", 0) == 0 for c in part_b.values())
    print(f"Part A: {sum(x['ok'] for x in part_a)}/{len(part_a)} ok")
    for x in part_a:
        print(f"  {'OK ' if x['ok'] else 'BAD'} {x['case']:16s} {x['variant']:18s} sent={x['sent']} {x['fails']}")
    print(f"Part B: {len(lcs)} lifecycles x {len(SCENARIOS)} scenarios, skipped={dict(skipped)}")
    for s, c in part_b.items():
        print(f"  {s:28s} {dict(c)}")
    for s, v in report["part_b"]["fail_examples"].items():
        print(f"  FAIL {s}: {v[:2]}")
    print(f"live risk files untouched: {report['live_risk_files_untouched']}  report: {args.out}")
    shutil.rmtree(_SANDBOX, ignore_errors=True)
    return 0 if (a_ok and b_ok) else 1


if __name__ == "__main__":
    raise SystemExit(main())
