"""Protection state machine: a stop missing from the open books is a question.

Per position (SYMBOL|SIDE), durable in ``protection_sm.json``:

  PROTECTED           exchange holds a covering stop (ids recorded)
  MISSING_UNVERIFIED  recorded stop ids left the open books; status not yet known
  TRIGGERED           a stop fired; its execution is working — the exit owns the position
  NAKED_CONFIRMED     queried: the stop is gone and did not close this quantity
  UNKNOWN             books / mode unavailable — no flatten, no restore, no new risk
  FLAT_VERIFY         position flat while recorded stop ids are unexplained

Closes are appended to ``closes``: FLAT_BY_STOP only when the vanished stop's
execution order is shown filled; FLAT_BY_SYSTEM_EXIT when a recorded exit
intent was in flight; otherwise FLAT_REASON_PENDING (已平仓／原因待核对).

An Algo ``FINISHED`` means "triggered then filled *or* cancelled"; it is never
taken as flat by itself — the actual order is queried.

``desired_stop`` (what the strategy wants) and ``confirmed`` (what the
exchange holds) are separate fields and never overwrite each other.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from pathlib import Path
from typing import Any

from engine.live.portfolio_risk_budget import order_id_int

logger = logging.getLogger(__name__)

SM_NAME = "protection_sm.json"

PROTECTED = "PROTECTED"
MISSING_UNVERIFIED = "MISSING_UNVERIFIED"
TRIGGERED = "TRIGGERED"
NAKED_CONFIRMED = "NAKED_CONFIRMED"
UNKNOWN = "UNKNOWN"
FLAT_VERIFY = "FLAT_VERIFY"

FLAT_BY_STOP = "FLAT_BY_STOP"
FLAT_BY_SYSTEM_EXIT = "FLAT_BY_SYSTEM_EXIT"
FLAT_REASON_PENDING = "FLAT_REASON_PENDING"

# per-order verification outcomes
O_ALIVE = "ALIVE"
O_FIRED_WORKING = "FIRED_WORKING"
O_FIRED_FILLED = "FIRED_FILLED"
O_GONE_NO_FILL = "GONE_NO_FILL"
O_UNKNOWN = "UNKNOWN"

_LOCK = threading.RLock()
_MAX_CLOSES = 300


def _f(v: Any) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


def _side(side: Any) -> str:
    s = str(side or "").upper().strip()
    if s in {"LONG", "BUY"}:
        return "LONG"
    if s in {"SHORT", "SELL"}:
        return "SHORT"
    return ""


def _rk(symbol: Any, side: Any) -> str:
    return f"{str(symbol or '').upper().strip()}|{_side(side)}"


def _path(state_dir: Path | str | None) -> Path | None:
    return Path(state_dir) / SM_NAME if state_dir else None


def _load(state_dir: Path | str | None) -> dict[str, Any]:
    p = _path(state_dir)
    doc: dict[str, Any] = {}
    if p is not None and p.exists():
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            raise ValueError("PROTECTION_SM_UNREADABLE")
        if not isinstance(doc, dict):
            raise ValueError("PROTECTION_SM_UNREADABLE")
    doc.setdefault("positions", {})
    doc.setdefault("closes", [])
    doc.setdefault("exits", {})
    return doc


def _save(state_dir: Path | str | None, doc: dict[str, Any]) -> None:
    p = _path(state_dir)
    if p is None:
        return
    p.parent.mkdir(parents=True, exist_ok=True)
    doc["closes"] = list(doc.get("closes") or [])[-_MAX_CLOSES:]
    tmp = p.with_suffix(p.suffix + ".tmp")
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(doc, ensure_ascii=False, indent=2) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, p)


def exit_intent_ttl_s() -> float:
    try:
        return max(15.0, float(os.environ.get("V5_EXIT_INTENT_TTL_S", "90") or 90))
    except (TypeError, ValueError):
        return 90.0


def _desired_stop(state_writer: Any, symbol: str, side: str) -> float:
    try:
        snap = (getattr(state_writer._state, "agents", None) or {}).get(symbol)
        pos = dict((getattr(snap, "v5_state", None) or {}).get("position") or {})
        if _side(pos.get("side")) == side:
            return _f(pos.get("stop_loss"))
    except Exception:
        pass
    return 0.0


def exit_reason_cn_from_link(exec_source: str = "", coid: str = "") -> str:
    """Close label from the linked order only. PnL sign is not evidence of a stop."""
    src = str(exec_source or "").upper()
    c = str(coid or "").upper()
    if "TAKE_PROFIT" in src:
        return "交易所止盈"
    if "TRAILING" in src:
        return "交易所跟踪止损"
    if "STOP" in src or c.startswith("V5S"):
        return "交易所止损"
    if c.startswith("V5U"):
        return "无保护平仓"
    if c.startswith("V5C") or src == "ACTIVE_EXIT_ORDER":
        return "系统平仓"
    return "已平仓／原因待核对"


def _close(doc: dict[str, Any], rk: str, rec: dict[str, Any], reason: str, now: float, **extra: Any) -> None:
    sym, sd = rk.split("|", 1)
    row = {
        "symbol": sym,
        "side": sd,
        "reason": reason,
        "reason_cn": {
            FLAT_BY_STOP: "交易所止损成交",
            FLAT_BY_SYSTEM_EXIT: "系统平仓",
        }.get(reason, "已平仓／原因待核对"),
        "ts": now,
        "last_state": rec.get("state"),
        "confirmed": rec.get("confirmed"),
        "desired_stop": rec.get("desired_stop"),
        "qty": rec.get("qty"),
    }
    row.update(extra)
    doc["closes"].append(row)
    doc["positions"].pop(rk, None)
    doc["exits"].pop(rk, None)
    logger.warning("[PROTECTION_SM] %s %s close=%s %s", sym, sd, reason, extra or "")


def observe_account(
    state_writer: Any,
    state_dir: Path | str | None,
    *,
    open_orders: Any,
    algo_orders: Any,
    hedge: bool | None,
    now: float | None = None,
) -> dict[str, str]:
    """One pass over every held position. Returns {rk: state}."""
    from engine.live.portfolio_risk_budget import STOP_CONFIRMED, STOP_PARTIAL, stop_coverage
    from engine.live.protection_slots import orders_for_symbol
    from engine.live.protection_truth import malformed_reason

    ts = float(now if now is not None else time.time())
    st = getattr(state_writer, "_state", None)
    if st is None:
        return {}
    authoritative = str(getattr(st, "positions_book_status", "") or "") == "AUTHORITATIVE"
    known = authoritative and not malformed_reason(open_orders, algo_orders) and hedge is not None
    with _LOCK:
        doc = _load(state_dir)
        recs = doc["positions"]
        live: dict[str, Any] = {}
        if authoritative:
            for p in dict(getattr(st, "exchange_positions", {}) or {}).values():
                q = abs(_f(p.get("quantity") if isinstance(p, dict) else getattr(p, "quantity", 0.0)))
                if q > 0:
                    g = (lambda k: p.get(k)) if isinstance(p, dict) else (lambda k: getattr(p, k, None))
                    live[_rk(g("symbol"), g("side"))] = (p, g, q)
        for rk, (p, g, qty) in live.items():
            sym, sd = rk.split("|", 1)
            rec = recs.setdefault(rk, {"state": "", "created": ts})
            rec["qty"] = qty
            rec["updated"] = ts
            desired = _desired_stop(state_writer, sym, sd)
            if desired > 0:
                rec["desired_stop"] = desired
            if not known:
                rec["state"] = UNKNOWN
                rec["why"] = "BOOK_OR_MODE_UNKNOWN"
                continue
            rows: list[dict[str, Any]] = []
            for src in (orders_for_symbol(open_orders, sym), orders_for_symbol(algo_orders, sym)):
                rows.extend(o for o in (src or []) if isinstance(o, dict))
            cov = stop_coverage(rows, side=sd, qty=qty, mark=_f(g("mark_price")), hedge=hedge)
            ids_now = list(cov.get("ids") or []) if cov.get("status") in {STOP_CONFIRMED, STOP_PARTIAL} else []
            if cov.get("status") == STOP_CONFIRMED:
                rec["state"] = PROTECTED
                rec["confirmed"] = {
                    "ids": ids_now,
                    "trigger": cov.get("trigger"),
                    "working": cov.get("working"),
                    "close_all": cov.get("close_all"),
                    "qty": qty,
                    "ts": ts,
                }
                rec.pop("missing", None)
                rec.pop("triggered", None)
                rec["why"] = ""
                continue
            if rec.get("state") in {TRIGGERED, NAKED_CONFIRMED}:
                continue
            prev_ids = list((rec.get("confirmed") or {}).get("ids") or [])
            gone = [i for i in prev_ids if i not in ids_now]
            if gone:
                if rec.get("state") != MISSING_UNVERIFIED:
                    rec["missing"] = {"ids": gone, "since": ts}
                rec["state"] = MISSING_UNVERIFIED
                rec["why"] = "STOP_LEFT_OPEN_BOOK"
            elif rec.get("state") == MISSING_UNVERIFIED:
                continue
            else:
                rec["state"] = NAKED_CONFIRMED
                rec["why"] = "PARTIAL_COVERAGE" if cov.get("status") == STOP_PARTIAL else "NO_STOP_ON_RECORD"
        if authoritative:
            for rk in [k for k in recs if k not in live]:
                rec = recs[rk]
                exit_rec = doc["exits"].get(rk)
                if rec.get("state") == FLAT_VERIFY:
                    continue
                trig = rec.get("triggered") or {}
                if _f(trig.get("filled")) > 0:
                    whole = _f(trig.get("filled")) + 1e-12 >= _f(trig.get("qty_at")) * 0.999
                    _close(
                        doc, rk, rec, FLAT_BY_STOP if whole else FLAT_REASON_PENDING, ts,
                        stop_filled=trig.get("filled"), qty_at_trigger=trig.get("qty_at"),
                    )
                    continue
                ids = list((rec.get("missing") or {}).get("ids") or []) or list((rec.get("confirmed") or {}).get("ids") or [])
                if ids:
                    rec["state"] = FLAT_VERIFY
                    rec["missing"] = {"ids": ids, "since": ts}
                    rec["exit_hint"] = dict(exit_rec) if exit_rec else None
                    continue
                if exit_rec:
                    _close(doc, rk, rec, FLAT_BY_SYSTEM_EXIT, ts, exit=exit_rec)
                else:
                    _close(doc, rk, rec, FLAT_REASON_PENDING, ts)
        _save(state_dir, doc)
        return {k: str(v.get("state") or "") for k, v in doc["positions"].items()}


def _split_id(oid: str) -> tuple[str, str]:
    kind, _, val = str(oid or "").partition(":")
    return kind, val


async def _order_outcome(client: Any, symbol: str, oid: str) -> tuple[str, float, str]:
    """(outcome, executed_qty, detail) for one recorded protective order."""
    kind, val = _split_id(oid)
    try:
        if kind in {"algoId", "clientAlgoId"}:
            a = await client.query_algo_order(
                algo_id=int(val) if kind == "algoId" else None,
                client_algo_id=val if kind == "clientAlgoId" else "",
            )
            st = str(a.get("algoStatus") or a.get("status") or "").upper()
            if st == "NEW":
                return O_ALIVE, 0.0, st
            if st in {"CANCELED", "CANCELLED", "EXPIRED", "REJECTED"}:
                return O_GONE_NO_FILL, 0.0, st
            actual = order_id_int(a.get("actualOrderId"))
            if st in {"TRIGGERING", "TRIGGERED"} and actual <= 0:
                return O_FIRED_WORKING, 0.0, st
            if actual <= 0:
                return O_UNKNOWN, 0.0, f"{st}:no_actual_order"
            o = await client.query_order(symbol, order_id=actual)
        elif kind in {"orderId", "clientOrderId"}:
            o = await client.query_order(
                symbol,
                order_id=int(val) if kind == "orderId" else None,
                client_order_id=val if kind == "clientOrderId" else "",
            )
        else:
            return O_UNKNOWN, 0.0, "unqueryable_id"
    except Exception as e:
        return O_UNKNOWN, 0.0, f"{type(e).__name__}:{getattr(e, 'code', '')}"
    st = str(o.get("status") or "").upper()
    exq = abs(_f(o.get("executedQty")))
    if st == "FILLED":
        return O_FIRED_FILLED, exq, st
    if st in {"NEW", "PARTIALLY_FILLED"}:
        # A regular STOP order still NEW has not fired; its actual execution order has.
        return (O_ALIVE if kind in {"orderId", "clientOrderId"} and st == "NEW" and exq <= 0 else O_FIRED_WORKING), exq, st
    if st in {"CANCELED", "EXPIRED", "REJECTED", "EXPIRED_IN_MATCH"}:
        return (O_FIRED_FILLED if exq > 0 else O_GONE_NO_FILL), exq, st
    return O_UNKNOWN, exq, st or "no_status"


async def verify_pending(
    client: Any,
    state_dir: Path | str | None,
    *,
    now: float | None = None,
    max_queries: int = 6,
) -> dict[str, str]:
    """Query the status of vanished stops; move each record to a proven state."""
    ts = float(now if now is not None else time.time())
    with _LOCK:
        doc = _load(state_dir)
        todo = [
            (rk, dict(rec))
            for rk, rec in doc["positions"].items()
            if rec.get("state") in {MISSING_UNVERIFIED, FLAT_VERIFY, TRIGGERED}
        ]
    budget = max(1, int(max_queries))
    results: dict[str, list[tuple[str, float, str]]] = {}
    for rk, rec in todo:
        ids = list((rec.get("missing") or {}).get("ids") or []) or list((rec.get("triggered") or {}).get("ids") or [])
        if not ids:
            continue
        sym = rk.split("|", 1)[0]
        outs = []
        for oid in ids:
            if budget <= 0:
                break
            budget -= 1
            outs.append((oid,) + await _order_outcome(client, sym, oid))
        if len(outs) == len(ids):
            results[rk] = outs
    changed: dict[str, str] = {}
    with _LOCK:
        doc = _load(state_dir)
        for rk, outs in results.items():
            rec = doc["positions"].get(rk)
            if rec is None:
                continue
            kinds = {o[1] for o in outs}
            filled = sum(o[2] for o in outs if o[1] in {O_FIRED_FILLED, O_FIRED_WORKING})
            detail = [f"{o[0]}={o[1]}:{o[3]}" for o in outs]
            flat = rec.get("state") == FLAT_VERIFY
            rec["verify"] = {"ts": ts, "detail": detail}
            if O_UNKNOWN in kinds:
                rec["why"] = "VERIFY_QUERY_UNKNOWN"
                changed[rk] = rec.get("state") or ""
                continue
            if flat:
                if O_FIRED_WORKING in kinds:
                    rec["why"] = "FLAT_BUT_STOP_EXECUTION_WORKING"
                    changed[rk] = FLAT_VERIFY
                elif O_FIRED_FILLED in kinds:
                    whole = filled + 1e-12 >= _f(rec.get("qty")) * 0.999
                    why = FLAT_BY_STOP if whole else FLAT_REASON_PENDING
                    _close(doc, rk, rec, why, ts, stop_filled=filled, verify=detail)
                    changed[rk] = why
                elif rec.get("exit_hint"):
                    _close(doc, rk, rec, FLAT_BY_SYSTEM_EXIT, ts, exit=rec.get("exit_hint"), verify=detail)
                    changed[rk] = FLAT_BY_SYSTEM_EXIT
                else:
                    _close(doc, rk, rec, FLAT_REASON_PENDING, ts, verify=detail)
                    changed[rk] = FLAT_REASON_PENDING
                continue
            # Reference size is what the stop protected, not the (possibly already reduced) book.
            qty_at = (
                _f((rec.get("triggered") or {}).get("qty_at"))
                or _f((rec.get("confirmed") or {}).get("qty"))
                or _f(rec.get("qty"))
            )
            if O_FIRED_WORKING in kinds:
                # The execution order owns the exit; keep re-checking it every pass.
                rec["state"] = TRIGGERED
                rec["triggered"] = {"ids": [o[0] for o in outs], "filled": filled, "ts": ts, "qty_at": qty_at}
                rec["why"] = "STOP_EXECUTING"
            elif O_FIRED_FILLED in kinds:
                rec["triggered"] = {"ids": [o[0] for o in outs], "filled": filled, "ts": ts, "qty_at": qty_at}
                live = _f(rec.get("qty"))
                expected = max(0.0, qty_at - filled)
                if filled + 1e-12 >= qty_at * 0.999:
                    rec["state"] = TRIGGERED
                    rec["why"] = "STOP_FILLED_AWAIT_FLAT"
                elif live > expected * (1.0 + 1e-6) + 1e-12:
                    # Book has not caught up with the fill: remainder not yet known.
                    rec["state"] = TRIGGERED
                    rec["why"] = "STOP_PARTIAL_AWAIT_BOOK"
                else:
                    # Execution is terminal and its fill is accounted: the true
                    # remainder is unprotected unless observe finds another stop.
                    rec["state"] = NAKED_CONFIRMED
                    rec["why"] = "STOP_EXEC_TERMINAL_REMAINDER_OPEN"
                    rec["remainder"] = live
            elif kinds == {O_ALIVE}:
                rec["state"] = PROTECTED
                rec["why"] = "STOP_STILL_WORKING"
            else:
                rec["state"] = NAKED_CONFIRMED
                rec["why"] = "STOP_GONE_WITHOUT_FILL"
            if rec["state"] != TRIGGERED:
                rec.pop("missing", None)
            changed[rk] = rec["state"]
        _save(state_dir, doc)
    for rk, stt in changed.items():
        logger.warning("[PROTECTION_SM] verify %s -> %s", rk, stt)
    return changed


def state_of(state_dir: Path | str | None, symbol: str, side: str) -> dict[str, Any]:
    try:
        with _LOCK:
            return dict(_load(state_dir)["positions"].get(_rk(symbol, side)) or {})
    except Exception as e:
        return {"state": UNKNOWN, "why": str(e)}


def may_flatten_unprotected(state_dir: Path | str | None, symbol: str, side: str) -> tuple[bool, str]:
    """Only a verified-naked position may be market-closed for lack of protection."""
    rec = state_of(state_dir, symbol, side)
    st = str(rec.get("state") or "")
    if st != NAKED_CONFIRMED:
        return False, f"{st or 'NOT_OBSERVED'}:{rec.get('why') or ''}"
    if exit_in_flight(state_dir, symbol, side):
        return False, "EXIT_IN_FLIGHT"
    return True, str(rec.get("why") or "")


def may_restore_protection(state_dir: Path | str | None, symbol: str, side: str) -> tuple[bool, str]:
    """A firing stop owns the exit; an unverified gap is checked before a new stop."""
    rec = state_of(state_dir, symbol, side)
    st = str(rec.get("state") or "")
    if st in {TRIGGERED, MISSING_UNVERIFIED, UNKNOWN, FLAT_VERIFY}:
        return False, f"{st}:{rec.get('why') or ''}"
    return True, st or "NOT_OBSERVED"


# ---------------------------------------------------------------------------
# Unified exit intents: one in-flight exit per position
# ---------------------------------------------------------------------------
EXIT_ACTIVE = {"PENDING", "SENT", "UNKNOWN"}
_MAX_EXIT_HISTORY = 200


def exit_in_flight(state_dir: Path | str | None, symbol: str, side: str, *, now: float | None = None) -> dict[str, Any] | None:
    """An active claim owns the exit until its order is proven terminal — TTL only schedules a check."""
    ts = float(now if now is not None else time.time())
    try:
        with _LOCK:
            rec = _load(state_dir)["exits"].get(_rk(symbol, side))
    except Exception:
        return {"status": "UNKNOWN"}
    if not rec or str(rec.get("status") or "") not in EXIT_ACTIVE:
        return None
    out = dict(rec)
    out["verify_due"] = ts - _f(rec.get("ts")) >= exit_intent_ttl_s()
    return out


def begin_exit(
    state_dir: Path | str | None,
    symbol: str,
    side: str,
    *,
    reason: str,
    coid: str,
    now: float | None = None,
) -> tuple[bool, str]:
    """Durably claim the exit before sending.

    Refused while a previous claim is active, however old: its order may still
    be working or filled with the report not yet in. ``verify_exits`` ends it.
    """
    ts = float(now if now is not None else time.time())
    try:
        with _LOCK:
            doc = _load(state_dir)
            rk = _rk(symbol, side)
            cur = doc["exits"].get(rk)
            if cur and str(cur.get("status") or "") in EXIT_ACTIVE:
                return False, f"EXIT_IN_FLIGHT:{cur.get('coid')}:{cur.get('reason')}:{cur.get('status')}"
            doc["exits"][rk] = {
                "coid": str(coid or ""),
                "reason": str(reason or "")[:200],
                "status": "PENDING",
                "ts": ts,
                "attempt": int((cur or {}).get("attempt") or 0) + 1,
            }
            _save(state_dir, doc)
        return True, "OK"
    except Exception as e:
        return False, f"EXIT_LEDGER_UNAVAILABLE:{e}"


def finish_exit(
    state_dir: Path | str | None,
    symbol: str,
    side: str,
    *,
    status: str,
    detail: str = "",
    now: float | None = None,
) -> None:
    """SENT / UNKNOWN keep the claim until verified; FAILED (nothing was sent) releases it.

    DONE ends the claim: only for an order whose terminal status was read back.
    """
    ts = float(now if now is not None else time.time())
    try:
        with _LOCK:
            doc = _load(state_dir)
            rk = _rk(symbol, side)
            cur = doc["exits"].get(rk)
            if not cur:
                return
            if status == "FAILED":
                doc["exits"].pop(rk, None)
            elif status == "DONE":
                if str(cur.get("status") or "") in EXIT_ACTIVE:
                    _end_claim(doc, rk, "DONE", ts, verify={"why": str(detail or "")[:200]})
            else:
                cur["status"] = str(status)
                cur["detail"] = str(detail or "")[:200]
                cur["updated"] = ts
            _save(state_dir, doc)
    except Exception:
        logger.exception("[PROTECTION_SM] finish_exit failed %s %s", symbol, side)


def _end_claim(doc: dict[str, Any], rk: str, status: str, ts: float, **detail: Any) -> None:
    cur = doc["exits"].get(rk) or {}
    cur = {**cur, "status": status, "ended": ts, **detail}
    doc["exits"][rk] = cur
    hist = list(doc.get("exit_history") or [])
    hist.append({"rk": rk, **cur})
    doc["exit_history"] = hist[-_MAX_EXIT_HISTORY:]


async def verify_exits(
    client: Any,
    state_dir: Path | str | None,
    *,
    now: float | None = None,
    max_queries: int = 4,
) -> dict[str, str]:
    """Claims past their TTL: query the original close order; end the claim only on proof."""
    from engine.live.portfolio_risk_budget import ORDER_TERMINAL, unknown_evidence_s

    ts = float(now if now is not None else time.time())
    ttl = exit_intent_ttl_s()
    try:
        with _LOCK:
            doc = _load(state_dir)
    except Exception:
        return {}
    todo = [
        (rk, dict(c)) for rk, c in doc["exits"].items()
        if str(c.get("status") or "") in EXIT_ACTIVE and ts - _f(c.get("ts")) >= ttl
    ]
    verdict: dict[str, tuple[str, dict[str, Any]]] = {}
    for rk, c in todo[: max(1, int(max_queries))]:
        sym, sd = rk.split("|", 1)
        coid = str(c.get("coid") or "")
        try:
            if not coid:
                raise LookupError("no_client_order_id")
            o = await client.query_order(sym, client_order_id=coid)
        except Exception as e:
            code = getattr(e, "code", None)
            if code != -2013:
                verdict[rk] = ("KEEP", {"why": f"QUERY_UNKNOWN:{code if code is not None else type(e).__name__}"})
                continue
            open_why: list[str] = []
            if ts - _f(c.get("ts")) < unknown_evidence_s():
                open_why.append("EVIDENCE_WINDOW")
            start_ms = int(max(0.0, _f(c.get("ts")) - 60.0) * 1000)
            known: set[int] = set()
            try:
                for h in await client.get_all_orders(sym, limit=200, start_time_ms=start_ms) or []:
                    if str(h.get("clientOrderId") or "") == coid:
                        open_why.append("IDENTITY_IN_HISTORY")
                    known.add(order_id_int(h.get("orderId")))
            except Exception as e2:
                open_why.append(f"ORDER_HISTORY_UNKNOWN:{type(e2).__name__}")
            close_side = "SELL" if sd == "LONG" else "BUY"
            try:
                trades = await client.get_user_trades(sym, limit=500, start_time_ms=start_ms)
                if any(
                    str(t.get("side") or "").upper() == close_side and order_id_int(t.get("orderId")) not in known
                    for t in trades or []
                ):
                    open_why.append("UNATTRIBUTED_CLOSE_FILL")
            except Exception as e3:
                open_why.append(f"TRADES_UNKNOWN:{type(e3).__name__}")
            if open_why:
                verdict[rk] = ("KEEP", {"why": "NOT_FOUND_EVIDENCE_OPEN:" + ",".join(open_why)})
            else:
                verdict[rk] = ("NEVER_ACCEPTED", {"why": "NOT_FOUND_EVIDENCE_CLOSED"})
            continue
        st = str(o.get("status") or "").upper()
        exq = abs(_f(o.get("executedQty")))
        if st in ORDER_TERMINAL:
            verdict[rk] = ("DONE", {"order_status": st, "executed_qty": exq})
        else:
            verdict[rk] = ("KEEP", {"why": f"ORDER_WORKING:{st}", "executed_qty": exq})
    out: dict[str, str] = {}
    if not verdict:
        return out
    with _LOCK:
        doc = _load(state_dir)
        for rk, (action, detail) in verdict.items():
            c = doc["exits"].get(rk)
            if not c or str(c.get("status") or "") not in EXIT_ACTIVE:
                continue
            if action == "KEEP":
                c["verify"] = {"ts": ts, **detail}
                logger.warning("[PROTECTION_SM] ALERT exit claim %s %s still owned: %s", rk, c.get("coid"), detail)
            else:
                _end_claim(doc, rk, action, ts, verify=detail)
            out[rk] = action if action != "KEEP" else f"KEEP:{detail.get('why')}"
        _save(state_dir, doc)
    return out


# ---------------------------------------------------------------------------
# The only way to send a close / reduce: claim, send, record, settle
# ---------------------------------------------------------------------------
# Exchange replied with a definite rejection: the order was never accepted.
_REJECT_CODES = frozenset({
    -1013, -1100, -1102, -1106, -1111, -1116, -1117,
    -2019, -2022, -2027, -4003, -4005, -4061, -4131, -4164,
})
_FILL_TERMINAL = frozenset({"FILLED", "CANCELED", "CANCELLED", "EXPIRED", "REJECTED", "EXPIRED_IN_MATCH"})


def exit_rejected_before_accept(error: Any) -> bool:
    import re

    from engine.order_reconcile import order_error_is_ambiguous

    msg = str(error or "")
    if msg.startswith("AMBIGUOUS_HEDGE_LEG"):
        return True
    if not msg or order_error_is_ambiguous(msg):
        return False
    m = re.search(r"\[(-\d+)\]", msg)
    return bool(m and int(m.group(1)) in _REJECT_CODES)


class ExitSend:
    __slots__ = ("status", "result", "why", "side", "coid")

    def __init__(self, status: str, result: Any = None, why: str = "", side: str = "", coid: str = "") -> None:
        self.status = status
        self.result = result
        self.why = why
        self.side = side
        self.coid = coid

    @property
    def sent(self) -> bool:
        return self.status in {"SENT", "DONE"}

    def __repr__(self) -> str:
        return f"ExitSend({self.status},{self.side},{self.coid},{self.why})"


async def _resolve_leg(client: Any, symbol: str) -> tuple[str, int]:
    rows: list[dict[str, Any]] = []
    get_many = getattr(client, "get_positions", None)
    if callable(get_many):
        rows = list(await get_many([symbol]) or [])
    else:
        one = await client.get_position(symbol)
        rows = [one] if isinstance(one, dict) else []
    legs: set[str] = set()
    for p in rows:
        if str(p.get("symbol") or symbol).upper() != str(symbol).upper():
            continue
        amt = _f(p.get("positionAmt"))
        if amt == 0:
            continue
        ps = str(p.get("positionSide") or "BOTH").upper()
        legs.add(ps if ps in {"LONG", "SHORT"} else ("LONG" if amt > 0 else "SHORT"))
    return (next(iter(legs)) if len(legs) == 1 else ""), len(legs)


async def guarded_close(
    client: Any,
    state_dir: Path | str | None,
    symbol: str,
    side: str,
    *,
    reason: str,
    coid: str,
    quantity: float | None = None,
    ratio: float | None = None,
    before_send: Any = None,
    now: float | None = None,
) -> ExitSend:
    """One in-flight exit per position, whichever path asks for it.

    DEDUPED / REFUSED: nothing was sent and ``before_send`` did not run.
    FAILED: nothing was accepted (no leg, or a definite rejection) — claim released.
    UNKNOWN: send outcome not known — claim kept for ``verify_exits``.
    SENT: accepted, not yet terminal — claim kept. DONE: terminal read back — claim ended.
    """
    sym = str(symbol or "").upper().strip()
    sd = _side(side)
    if not sd:
        try:
            sd, n_legs = await _resolve_leg(client, sym)
        except Exception as e:
            return ExitSend("REFUSED", why=f"SIDE_UNKNOWN:{type(e).__name__}")
        if n_legs == 0:
            return ExitSend("FAILED", why="NO_LEG")
        if not sd:
            return ExitSend("REFUSED", why="AMBIGUOUS_HEDGE_LEG")
    cid = str(coid or "").strip() or f"V5C_{sym[:10]}_{int(time.time() * 1000)}"[:36]
    ok, why = begin_exit(state_dir, sym, sd, reason=reason, coid=cid, now=now)
    if not ok:
        logger.warning("[PROTECTION_SM] exit %s %s not sent (%s): %s", sym, sd, reason, why)
        return ExitSend("DEDUPED", why=why, side=sd, coid=cid)
    if before_send is not None:
        try:
            await before_send()
        except Exception as e:
            logger.warning("[PROTECTION_SM] exit %s %s before_send failed: %s", sym, sd, e)
    result: Any = None
    try:
        if ratio is not None:
            result = await client.reduce_position(sym, reduce_ratio=float(ratio), client_order_id=cid, position_side=sd)
        elif quantity is not None:
            result = await client.close_position(sym, client_order_id=cid, position_side=sd, quantity=float(quantity))
        else:
            result = await client.close_position(sym, client_order_id=cid, position_side=sd)
    except Exception as e:
        finish_exit(state_dir, sym, sd, status="UNKNOWN", detail=f"{type(e).__name__}:{e}")
        return ExitSend("UNKNOWN", why=f"{type(e).__name__}:{e}"[:200], side=sd, coid=cid)
    err = getattr(result, "error", None) if result is not None else None
    if result is None:
        finish_exit(state_dir, sym, sd, status="FAILED", detail="NO_LEG")
        return ExitSend("FAILED", None, "NO_LEG", sd, cid)
    if err:
        if exit_rejected_before_accept(err):
            finish_exit(state_dir, sym, sd, status="FAILED", detail=str(err))
            return ExitSend("FAILED", result, str(err)[:200], sd, cid)
        finish_exit(state_dir, sym, sd, status="UNKNOWN", detail=str(err))
        return ExitSend("UNKNOWN", result, str(err)[:200], sd, cid)
    st = str(getattr(result, "status", "") or "").upper()
    if st not in _FILL_TERMINAL and callable(getattr(client, "query_order", None)):
        try:
            o = await client.query_order(sym, client_order_id=cid)
            st = str((o or {}).get("status") or st).upper()
        except Exception:
            pass
    if st in _FILL_TERMINAL:
        finish_exit(state_dir, sym, sd, status="DONE", detail=f"ORDER_{st}")
        return ExitSend("DONE", result, st, sd, cid)
    finish_exit(state_dir, sym, sd, status="SENT", detail=st)
    return ExitSend("SENT", result, st, sd, cid)


# ---------------------------------------------------------------------------
# -2021: the stop would trigger immediately
# ---------------------------------------------------------------------------
def assess_stop_reject(
    *,
    side: str,
    stop: float,
    working_type: str,
    last_price: float,
    mark_price: float,
    position_qty: float | None,
    exit_inflight: bool,
) -> tuple[str, str]:
    """-2021 is a fact about price vs trigger on one price source, not an exit order.

    Returns (action, why), action in EXIT / WAIT / REPAIR / FLAT / UNKNOWN.
    EXIT only when the position still exists, the stop's own price source has
    crossed the stop, and no other exit is in flight.
    """
    sd = _side(side)
    if position_qty is None:
        return "UNKNOWN", "POSITION_UNKNOWN"
    if position_qty <= 0:
        return "FLAT", "POSITION_FLAT"
    if sd not in {"LONG", "SHORT"} or float(stop or 0.0) <= 0:
        return "UNKNOWN", "SIDE_OR_STOP_INVALID"
    wt = str(working_type or "CONTRACT_PRICE").upper()
    ref = float(mark_price or 0.0) if wt == "MARK_PRICE" else float(last_price or 0.0)
    if ref <= 0:
        return "UNKNOWN", f"PRICE_UNKNOWN:{wt}"
    crossed = ref <= float(stop) if sd == "LONG" else ref >= float(stop)
    if not crossed:
        return "REPAIR", f"NOT_CROSSED:{wt}:{ref:.8f}vs{float(stop):.8f}"
    if exit_inflight:
        return "WAIT", "EXIT_IN_FLIGHT"
    return "EXIT", f"CROSSED:{wt}:{ref:.8f}vs{float(stop):.8f}"
