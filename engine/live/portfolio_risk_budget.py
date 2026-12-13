"""Portfolio stop-dollar budget against the drawdown kill line.

    headroom = equity - kill_line - book_loss_to_stops - reserved - buffer

Risk always has exactly one durable owner:

    order reservation (pre-submit)  --transfer_fill-->  position-risk row

``transfer_fill`` moves the filled part of an order from its reservation into
the position-risk book in one atomic ledger write; the unfilled part stays
reserved. A confirmed stop never releases anything. A position row leaves the
book only after the authoritative position book shows it flat (or smaller)
and a balance snapshot taken *after* that observation exists, so the realized
loss is inside equity before the open risk stops being counted.

A position whose covering stop is not exchange-confirmed blocks new risk.
An over-budget fill opens ``BREACH_OPEN`` until the position is flat or a
full covering stop bounds loss within allowance (plus a small fee/slippage
tolerance — otherwise a few cents of overshoot can latch and starve all opens).
Margin / notional bounds are a display estimate, never an approval.

Headroom sizes and refuses opens only when ``V5_RISK_HEADROOM_SIZE_GATE`` is
on (default off): the 50% Active / 7-slot margin topology plus the per-trade
stop-risk cap is the sizing contract; the kill switch still halts at the line.
"""
from __future__ import annotations

import json
import logging
import os
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)

LEDGER_NAME = "risk_reservations.json"

ST_RESERVED = "RESERVED"
ST_SUBMITTED = "SUBMITTED"
ST_UNKNOWN = "UNKNOWN"
ST_FILLED = "FILLED"

STOP_CONFIRMED = "CONFIRMED"
STOP_PARTIAL = "PARTIAL"
STOP_NONE = "NONE"
STOP_UNKNOWN = "UNKNOWN"

TREND_CLASS = frozenset({"TREND", "FAST_PROBE"})
ORDER_TERMINAL = frozenset({"FILLED", "CANCELED", "EXPIRED", "REJECTED", "EXPIRED_IN_MATCH"})

SL_MARKET_TYPES = frozenset({"STOP_MARKET"})
SL_LIMIT_TYPES = frozenset({"STOP", "STOP_LOSS", "STOP_LOSS_LIMIT"})

_LOCK = threading.RLock()
_STOPS: dict[tuple[str, str], dict[str, Any]] = {}


def _env_float(name: str, default: float) -> float:
    raw = str(os.environ.get(name, "") or "").strip()
    if not raw:
        return float(default)
    try:
        return float(raw)
    except (TypeError, ValueError):
        return float(default)


def _f(v: Any, default: float = 0.0) -> float:
    try:
        return float(v)
    except (TypeError, ValueError):
        return float(default)


def _side(side: Any) -> str:
    s = str(side or "").upper().strip()
    if s in {"LONG", "BUY"}:
        return "LONG"
    if s in {"SHORT", "SELL"}:
        return "SHORT"
    return ""


def _truthy(v: Any) -> bool:
    return v is True or str(v or "").strip().lower() == "true"


def _rk(symbol: Any, side: Any) -> str:
    return f"{str(symbol or '').upper().strip()}|{_side(side)}"


def taker_fee() -> float:
    return max(0.0, _env_float("V5_RISK_TAKER_FEE", 0.0005))


def stop_slippage() -> float:
    return max(0.0, _env_float("V5_RISK_STOP_SLIPPAGE", 0.0005))


def entry_slippage() -> float:
    return max(0.0, _env_float("V5_RISK_ENTRY_SLIPPAGE", 0.0005))


def trend_risk_pct() -> float:
    pct = _env_float("V5_TREND_RISK_PCT", 0.01)
    if pct > 1.0:
        pct /= 100.0
    return max(0.0, pct)


def is_trend_class(engine_source: Any = "", entry_mode: Any = "") -> bool:
    return (
        str(engine_source or "").upper().strip() in TREND_CLASS
        or str(entry_mode or "").upper().strip() in TREND_CLASS
    )


def cost_per_unit(entry: float, stop: float) -> float:
    """Fee + slippage on the entry fill, fee + slippage on the stop fill."""
    e = abs(float(entry or 0.0))
    s = abs(float(stop or 0.0))
    return e * (taker_fee() + entry_slippage()) + s * (taker_fee() + stop_slippage())


def planned_risk_usd(entry: float, stop: float, qty: float) -> float:
    """Planned stop loss including costs. An estimate: stops can slip further."""
    e = float(entry or 0.0)
    s = float(stop or 0.0)
    q = abs(float(qty or 0.0))
    if e <= 0 or s <= 0 or q <= 0:
        return 0.0
    return q * (abs(e - s) + cost_per_unit(e, s))


def filled_risk_usd(fill: float, stop: float, qty: float) -> float:
    """Risk of a done fill: its slippage is already in the price, so only fees remain."""
    e = float(fill or 0.0)
    s = float(stop or 0.0)
    q = abs(float(qty or 0.0))
    if e <= 0 or s <= 0 or q <= 0:
        return 0.0
    return q * (abs(e - s) + e * taker_fee() + s * (taker_fee() + stop_slippage()))


def max_qty_for_risk(entry: float, stop: float, risk_usd: float) -> float:
    e = float(entry or 0.0)
    s = float(stop or 0.0)
    per_unit = abs(e - s) + cost_per_unit(e, s)
    if e <= 0 or s <= 0 or per_unit <= 0 or risk_usd <= 0:
        return 0.0
    return float(risk_usd) / per_unit


# ---------------------------------------------------------------------------
# Exchange-confirmed stops
# ---------------------------------------------------------------------------
def stop_note_stale_s() -> float:
    return max(30.0, _env_float("V5_RISK_STOP_NOTE_STALE_S", 180.0))


def order_type(o: dict[str, Any]) -> str:
    return str(o.get("orderType") or o.get("type") or o.get("origType") or "").upper().strip()


def order_id_int(v: Any) -> int:
    """Exchange ids exceed 2**53 (ETHUSDT orderIds): never round-trip through float."""
    if isinstance(v, bool):
        return 0
    if isinstance(v, int):
        return v
    s = str(v or "").strip()
    if s.isdigit():
        return int(s)
    try:
        return int(s.split(".", 1)[0]) if s.replace(".", "", 1).isdigit() else 0
    except ValueError:
        return 0


def order_key(o: dict[str, Any]) -> str:
    for k in ("algoId", "orderId"):
        v = order_id_int(o.get(k))
        if v > 0:
            return f"{k}:{v}"
    for k in ("clientAlgoId", "clientOrderId"):
        v = str(o.get(k) or "").strip()
        if v:
            return f"{k}:{v}"
    return ""


def _order_ms(o: dict[str, Any]) -> float:
    for k in ("createTime", "time", "bookTime"):
        v = _f(o.get(k))
        if v > 0:
            return v
    return 0.0


def _remaining_qty(o: dict[str, Any]) -> float:
    q = abs(_f(o.get("quantity", o.get("origQty", 0.0))))
    done = abs(_f(o.get("executedQty", 0.0)))
    return max(0.0, q - done) if done > 0 else q


def stop_coverage(
    orders: Any,
    *,
    side: str,
    qty: float,
    mark: float,
    hedge: bool | None,
    lifecycle_start: float = 0.0,
) -> dict[str, Any]:
    """Which exchange orders really close this position at a guaranteed trigger.

    Hedge mode has no reduceOnly: closing-only means positionSide == the
    position's side plus the opposite order side. One-way mode needs BOTH plus
    reduceOnly / closePosition. TP / trailing are not stops; STOP (limit) may
    not fill at the trigger and is not counted as a guaranteed exit.
    """
    sd = _side(side)
    if hedge is None:
        return {"status": STOP_UNKNOWN, "why": "POSITION_MODE_UNKNOWN", "rejected": []}
    closing = "SELL" if sd == "LONG" else "BUY"
    seen: set[str] = set()
    triggers: list[float] = []
    ids: list[str] = []
    working: set[str] = set()
    rejected: list[str] = []
    covered = 0.0
    close_all = False
    for o in list(orders or []):
        if not isinstance(o, dict):
            continue
        t = order_type(o)
        if t not in SL_MARKET_TYPES and t not in SL_LIMIT_TYPES:
            continue
        oid = order_key(o) or f"anon:{len(seen)}"
        if oid in seen:
            continue
        seen.add(oid)
        if str(o.get("side") or "").upper() != closing:
            rejected.append(f"{oid}:side")
            continue
        ps = str(o.get("positionSide") or "").upper().strip()
        cp = _truthy(o.get("closePosition"))
        if hedge:
            if ps != sd:
                rejected.append(f"{oid}:positionSide={ps or '-'}")
                continue
        else:
            if ps not in {"", "BOTH"}:
                rejected.append(f"{oid}:positionSide={ps}")
                continue
            if not (cp or _truthy(o.get("reduceOnly"))):
                rejected.append(f"{oid}:not_close_only")
                continue
        trig = _f(o.get("triggerPrice", o.get("stopPrice", 0.0)))
        if trig <= 0:
            rejected.append(f"{oid}:no_trigger")
            continue
        if mark > 0 and ((sd == "LONG" and trig >= mark) or (sd == "SHORT" and trig <= mark)):
            rejected.append(f"{oid}:not_adverse")
            continue
        if lifecycle_start > 0 and not cp:
            ms = _order_ms(o)
            if ms > 0 and ms / 1000.0 < lifecycle_start - 60.0:
                rejected.append(f"{oid}:prior_lifecycle")
                continue
        if t in SL_LIMIT_TYPES:
            rejected.append(f"{oid}:stop_limit_not_guaranteed")
            continue
        triggers.append(trig)
        ids.append(oid)
        working.add(str(o.get("workingType") or "CONTRACT_PRICE").upper())
        if cp:
            close_all = True
        else:
            covered += _remaining_qty(o)
    if not triggers:
        return {"status": STOP_NONE, "rejected": rejected}
    q = abs(float(qty or 0.0))
    trig = min(triggers) if sd == "LONG" else max(triggers)
    cov = q if close_all else min(covered, q)
    full = close_all or (q > 0 and cov + 1e-12 >= q * 0.999)
    return {
        "status": STOP_CONFIRMED if full else STOP_PARTIAL,
        "trigger": float(trig),
        "covered": float(cov),
        "close_all": bool(close_all),
        "ids": ids,
        "working": sorted(working),
        "rejected": rejected,
    }


def note_book_stops(
    state_writer: Any,
    open_orders: Any,
    algo_orders: Any,
    *,
    hedge: bool | None,
    now: float | None = None,
    lifecycles: dict[str, float] | None = None,
) -> int:
    """One account-wide pass: every held position, inside or outside the universe."""
    from engine.live.protection_slots import orders_for_symbol
    from engine.live.protection_truth import malformed_reason

    ts = float(now if now is not None else time.time())
    st = getattr(state_writer, "_state", None)
    if st is None or str(getattr(st, "positions_book_status", "") or "") != "AUTHORITATIVE":
        return 0
    bad = malformed_reason(open_orders, algo_orders)
    held: set[tuple[str, str]] = set()
    for p in dict(getattr(st, "exchange_positions", {}) or {}).values():
        qty = abs(_f(_row(p, "quantity")))
        if qty <= 0:
            continue
        sym = str(_row(p, "symbol") or "").upper()
        sd = _side(_row(p, "side"))
        if not sym or not sd:
            continue
        held.add((sym, sd))
        rows: list[dict[str, Any]] = []
        for src in (orders_for_symbol(open_orders, sym), orders_for_symbol(algo_orders, sym)):
            rows.extend(o for o in (src or []) if isinstance(o, dict))
        observed = stop_coverage(
            rows,
            side=sd,
            qty=qty,
            mark=_f(_row(p, "mark_price")),
            hedge=hedge,
            lifecycle_start=float((lifecycles or {}).get(_rk(sym, sd), 0.0) or 0.0),
        )
        # A matching active stop from either successfully fetched endpoint is
        # positive proof even when the other endpoint timed out.  Absence is
        # only proof when both books are known.
        preserve_previous_ts = False
        if bad and observed.get("status") != STOP_CONFIRMED:
            previous = _STOPS.get((sym, sd))
            if (
                previous
                and previous.get("status") == STOP_CONFIRMED
                and ts - float(previous.get("ts", 0.0) or 0.0) <= stop_note_stale_s()
            ):
                note = dict(previous)
                note["why"] = f"{bad}:LAST_CONFIRMED"
                note["observed_unknown_at"] = ts
                preserve_previous_ts = True
            else:
                note = {"status": STOP_UNKNOWN, "why": bad, "rejected": observed.get("rejected", [])}
        else:
            note = observed
        if not preserve_previous_ts:
            note["ts"] = ts
        with _LOCK:
            _STOPS[(sym, sd)] = note
    with _LOCK:
        for key in [k for k in _STOPS if k not in held]:
            _STOPS.pop(key, None)
    return len(held)


def confirmed_stop(symbol: str, side: str, *, now: float | None = None) -> dict[str, Any]:
    ts = float(now if now is not None else time.time())
    note = _STOPS.get((str(symbol or "").upper().strip(), _side(side)))
    if not note:
        return {"status": STOP_UNKNOWN}
    if ts - float(note.get("ts", 0.0) or 0.0) > stop_note_stale_s():
        return {"status": STOP_UNKNOWN, "stale": True, "ts": note.get("ts")}
    return dict(note)


def reset_for_tests() -> None:
    _STOPS.clear()


# ---------------------------------------------------------------------------
# Durable ledger: reservations + position-risk rows
# ---------------------------------------------------------------------------
def _row(p: Any, key: str) -> Any:
    if isinstance(p, dict):
        return p.get(key)
    return getattr(p, key, None)


def _ledger_path(state_dir: Path | str | None) -> Path | None:
    if not state_dir:
        return None
    return Path(state_dir) / LEDGER_NAME


def _load(state_dir: Path | str | None) -> dict[str, Any]:
    p = _ledger_path(state_dir)
    if p is None or not p.exists():
        doc: dict[str, Any] = {}
    else:
        try:
            doc = json.loads(p.read_text(encoding="utf-8"))
        except Exception:
            # Unreadable budget state must not read as "nothing reserved".
            raise ValueError("RISK_LEDGER_UNREADABLE")
        if not isinstance(doc, dict):
            raise ValueError("RISK_LEDGER_UNREADABLE")
    doc.setdefault("reservations", {})
    doc.setdefault("trend_opens", [])
    doc.setdefault("positions", {})
    doc.setdefault("breaches", {})
    return doc


def _save(state_dir: Path | str | None, doc: dict[str, Any]) -> None:
    p = _ledger_path(state_dir)
    if p is None:
        return
    p.parent.mkdir(parents=True, exist_ok=True)
    tmp = p.with_suffix(p.suffix + ".tmp")
    # One file holds reservations and position rows, so a handover is a single
    # replace: a crash leaves either the old or the new document, never neither.
    with open(tmp, "w", encoding="utf-8") as fh:
        fh.write(json.dumps(doc, ensure_ascii=False, indent=2) + "\n")
        fh.flush()
        os.fsync(fh.fileno())
    os.replace(tmp, p)


def reserved_total(doc: dict[str, Any], *, exclude: str = "") -> float:
    total = 0.0
    for key, r in (doc.get("reservations") or {}).items():
        if exclude and key == exclude:
            continue
        try:
            total += max(0.0, float(r.get("risk_usd") or 0.0))
        except (TypeError, ValueError, AttributeError):
            continue
    return total


# ---------------------------------------------------------------------------
# Headroom
# ---------------------------------------------------------------------------
@dataclass
class BookRow:
    symbol: str
    side: str
    qty: float
    mark: float
    loss_usd: float
    basis: str
    stop: float = 0.0
    stop_ts: float = 0.0
    source: str = ""
    # loss_usd = price_loss + exit_fee + slip_buffer for a confirmed stop.
    # Entry fees are already in equity and are not charged again.
    price_loss: float = 0.0
    exit_fee: float = 0.0
    slip_buffer: float = 0.0


@dataclass
class Headroom:
    ok: bool
    reason: str = ""
    equity: float = 0.0
    kill_line: float = 0.0
    book_loss: float = 0.0
    reserved: float = 0.0
    buffer: float = 0.0
    headroom: float = 0.0
    rows: list[BookRow] = field(default_factory=list)
    unconfirmed: list[str] = field(default_factory=list)
    breaches: list[str] = field(default_factory=list)
    equity_ts: float = 0.0
    book_ts: float = 0.0
    peak: float = 0.0
    peak_ts: float = 0.0
    reservations: list[dict[str, Any]] = field(default_factory=list)

    def block_reason(self) -> str:
        if not self.ok:
            return f"RiskBudget:UNKNOWN({self.reason})"
        if self.unconfirmed:
            return f"RiskBudget:PROTECTION_UNCONFIRMED({','.join(self.unconfirmed)})"
        if self.breaches:
            return f"RiskBudget:BREACH_OPEN({','.join(self.breaches)})"
        return ""

    def book_parts(self) -> dict[str, float]:
        """Confirmed-stop rows split; unconfirmed estimates are reported separately."""
        out = {"price_loss": 0.0, "exit_fee": 0.0, "slip_buffer": 0.0, "unconfirmed_estimate": 0.0}
        for r in self.rows:
            if r.basis == "STOP":
                out["price_loss"] += r.price_loss
                out["exit_fee"] += r.exit_fee
                out["slip_buffer"] += r.slip_buffer
            else:
                out["unconfirmed_estimate"] += r.loss_usd
        return out

    def summary(self) -> str:
        p = self.book_parts()
        return (
            f"eq={self.equity:.2f} line={self.kill_line:.2f} price_loss={p['price_loss']:.2f} "
            f"exit_fee={p['exit_fee']:.2f} slip={p['slip_buffer']:.2f} est={p['unconfirmed_estimate']:.2f} "
            f"reserved={self.reserved:.2f} safety_buffer={self.buffer:.2f} headroom={self.headroom:.2f}"
        )


def headroom_gates_size() -> bool:
    raw = str(os.environ.get("V5_RISK_HEADROOM_SIZE_GATE", "0") or "0").strip().lower()
    return raw in {"1", "true", "yes", "y", "on"}


def balance_stale_s() -> float:
    return max(30.0, _env_float("V5_RISK_BALANCE_STALE_S", 180.0))


def _kill_line(state_dir: Path | str | None) -> tuple[float, float, float]:
    from engine.live.risk_guards import _read_equity_hwm_doc

    doc = _read_equity_hwm_doc(state_dir)
    peak = _f(doc.get("peak_equity"))
    if peak <= 0:
        raise ValueError("PEAK_UNKNOWN")
    dd = _env_float("V5_KILL_SWITCH_MAX_DRAWDOWN_PCT", 0.25)
    if dd > 1.0:
        dd /= 100.0
    return peak * (1.0 - dd), peak, _f(doc.get("updated_ts"))


def _bound_estimate(p: Any, qty: float, mark: float) -> tuple[float, str]:
    iso = _f(_row(p, "isolated_margin")) if p is not None else 0.0
    if p is not None and str(_row(p, "margin_type") or "").lower() == "isolated" and iso > 0:
        return iso + qty * mark * taker_fee(), "MARGIN_BOUND"
    return qty * mark * (1.0 + taker_fee()), "NOTIONAL_BOUND"


def _row_note(r: dict[str, Any]) -> dict[str, Any]:
    return {
        "status": str(r.get("stop_status") or STOP_UNKNOWN),
        "trigger": _f(r.get("stop_trigger")),
        "covered": _f(r.get("stop_covered")),
        "close_all": bool(r.get("stop_close_all")),
        "ts": _f(r.get("stop_ts")),
    }


def _observation_settled(seen: float, *, book_ts: float, bal_ts: float) -> bool:
    """A later authoritative snapshot, and a balance taken after the first one.

    Closing fills are kept for the audit. They are not the latch: a ledger qty that
    was stacked past what the exchange held can never be matched, and that used to
    block every new open. Two agreeing snapshots plus a newer balance mean the
    exchange quantity is the position.
    """
    if seen <= 0 or book_ts <= seen:
        return False
    return bal_ts >= seen + equity_settle_s()


def _flat_settled(row: dict[str, Any], *, book_ts: float, bal_ts: float) -> bool:
    return _observation_settled(_f(row.get("flat_seen")), book_ts=book_ts, bal_ts=bal_ts)


def compute_headroom(
    state_writer: Any,
    state_dir: Path | str | None,
    *,
    doc: dict[str, Any] | None = None,
    exclude: str = "",
    now: float | None = None,
) -> Headroom:
    ts = float(now if now is not None else time.time())
    st = getattr(state_writer, "_state", None)
    bal = getattr(st, "balance", None)
    if st is None or bal is None:
        return Headroom(False, "STATE_UNAVAILABLE")
    if str(getattr(st, "positions_book_status", "") or "") != "AUTHORITATIVE":
        return Headroom(False, f"POSITIONS_BOOK:{getattr(st, 'positions_book_status', '') or 'EMPTY'}")
    if not bool(getattr(bal, "sync_ok", False)):
        return Headroom(False, "BALANCE_SYNC_FAILED")
    bal_ts = _f(getattr(bal, "timestamp", 0.0))
    if bal_ts <= 0 or ts - bal_ts > balance_stale_s():
        return Headroom(False, "BALANCE_STALE", equity_ts=bal_ts)
    equity = _f(getattr(bal, "total_balance", 0.0)) + _f(getattr(bal, "unrealized_pnl", 0.0))
    if equity <= 0:
        return Headroom(False, "EQUITY_UNKNOWN")
    try:
        line, peak, peak_ts = _kill_line(state_dir)
        ledger = doc if doc is not None else _load(state_dir)
    except Exception as e:
        return Headroom(False, str(e) or type(e).__name__, equity=equity, equity_ts=bal_ts)
    live: dict[str, Any] = {}
    for p in dict(getattr(st, "exchange_positions", {}) or {}).values():
        if abs(_f(_row(p, "quantity"))) > 0:
            live[_rk(_row(p, "symbol"), _row(p, "side"))] = p
    book_rows = dict(ledger.get("positions") or {})
    book_ts = _f(getattr(st, "positions_book_ts", 0.0))
    rows: list[BookRow] = []
    unconfirmed: list[str] = []
    for key in sorted(set(live) | set(book_rows)):
        sym, sd = key.split("|", 1)
        p = live.get(key)
        r = book_rows.get(key) or {}
        if p is None and _flat_settled(r, book_ts=book_ts, bal_ts=bal_ts):
            continue
        # A live position is the exchange quantity. A larger ledger qty is a
        # bookkeeping surplus, not an extra naked position.
        qty = abs(_f(_row(p, "quantity"))) if p is not None else abs(_f(r.get("qty")))
        if qty <= 0:
            continue
        mark = (
            (_f(_row(p, "mark_price")) or _f(_row(p, "entry_price")) if p is not None else 0.0)
            or _f(r.get("last_mark"))
            or _f(r.get("avg"))
        )
        note = confirmed_stop(sym, sd, now=ts) if p is not None else _row_note(r)
        source = "LIVE+LEDGER" if (p is not None and r) else ("LIVE" if p is not None else "LEDGER")
        trig = _f(note.get("trigger"))
        covering = note.get("status") == STOP_CONFIRMED and trig > 0 and (
            bool(note.get("close_all")) or _f(note.get("covered")) + 1e-12 >= qty * 0.999
        )
        if covering:
            adverse = (mark - trig) if sd == "LONG" else (trig - mark)
            price_loss = max(0.0, adverse) * qty
            exit_fee = qty * trig * taker_fee()
            slip = qty * trig * stop_slippage()
            rows.append(BookRow(
                sym, sd, qty, mark, price_loss + exit_fee + slip, "STOP", trig, _f(note.get("ts")), source,
                price_loss=price_loss, exit_fee=exit_fee, slip_buffer=slip,
            ))
        else:
            status = str(note.get("status") or STOP_UNKNOWN)
            unconfirmed.append(f"{sym}:{sd}:{status}")
            est, basis = _bound_estimate(p, qty, mark)
            rows.append(BookRow(sym, sd, qty, mark, est, f"UNCONFIRMED_ESTIMATE:{basis}:{status}", trig, _f(note.get("ts")), source))
    open_breaches = [
        k for k, b in (ledger.get("breaches") or {}).items()
        if str((b or {}).get("row") or "") in book_rows or str((b or {}).get("row") or "") in live
    ]
    book = sum(r.loss_usd for r in rows)
    reserved = reserved_total(ledger, exclude=exclude)
    # Sized off the peak: an equity-scaled buffer would shrink as losses realize.
    buf = max(_env_float("V5_RISK_HEADROOM_BUFFER_USD", 1.0), peak * _env_float("V5_RISK_HEADROOM_BUFFER_PCT", 0.005))
    head = equity - line - book - reserved - buf
    res_view = [
        {"key": k, **{f: r.get(f) for f in ("symbol", "side", "engine", "status", "risk_usd", "created", "updated")}}
        for k, r in (ledger.get("reservations") or {}).items()
        if k != exclude
    ]
    return Headroom(
        True, "", equity, line, book, reserved, buf, head, rows, unconfirmed, open_breaches,
        equity_ts=bal_ts,
        book_ts=book_ts,
        peak=peak,
        peak_ts=peak_ts,
        reservations=res_view,
    )


# ---------------------------------------------------------------------------
# Trend throttle (portfolio level, durable, counts in-flight)
# ---------------------------------------------------------------------------
def _trend_limits() -> tuple[int, float, int, float, float]:
    return (
        max(0, int(_env_float("V5_TREND_MAX_OPENS_PER_WINDOW", 1))),
        max(60.0, _env_float("V5_TREND_OPEN_WINDOW_S", 1800.0)),
        max(0, int(_env_float("V5_TREND_MAX_SAME_SIDE", 2))),
        max(600.0, _env_float("V5_TREND_EPISODE_WINDOW_S", 14400.0)),
        max(0.0, _env_float("V5_TREND_EPISODE_LOSS_PCT", 0.02)),
    )


def _episode_loss(state_writer: Any, opens: list[dict[str, Any]], side: str, since: float) -> float:
    """Realized net loss of trend opens on this side since the episode start."""
    keys = [
        (str(o.get("symbol") or ""), float(o.get("ts") or 0.0))
        for o in opens
        if _side(o.get("side")) == side and float(o.get("ts") or 0.0) >= since
    ]
    if not keys:
        return 0.0
    loss = 0.0
    for t in list(getattr(getattr(state_writer, "_state", None), "trades", []) or []):
        sym = str(getattr(t, "symbol", "") or "").upper()
        if _side(getattr(t, "side", "")) != side:
            continue
        opened = float(getattr(t, "opened_at", 0.0) or getattr(t, "open_fill_ts", 0.0) or 0.0)
        if not any(sym == k_sym and abs(opened - k_ts) <= 180.0 for k_sym, k_ts in keys):
            continue
        net = float(getattr(t, "pnl_usd", 0.0) or 0.0) - abs(float(getattr(t, "fee_usd", 0.0) or 0.0))
        if net < 0:
            loss += -net
    return loss


def trend_throttle_reason(
    doc: dict[str, Any],
    state_writer: Any,
    *,
    symbol: str,
    side: str,
    equity: float,
    now: float,
) -> str:
    max_n, win_s, max_side, ep_s, ep_pct = _trend_limits()
    opens = [o for o in (doc.get("trend_opens") or []) if isinstance(o, dict)]
    recent = [o for o in opens if now - float(o.get("ts") or 0.0) < win_s]
    if max_n > 0 and len(recent) >= max_n:
        return f"TrendThrottle:opens({len(recent)}>={max_n}/{int(win_s)}s)"
    sd = _side(side)
    live_keys = set()
    st = getattr(state_writer, "_state", None)
    for p in dict(getattr(st, "exchange_positions", {}) or {}).values():
        if abs(_f(_row(p, "quantity"))) > 0:
            live_keys.add((str(_row(p, "symbol") or "").upper(), _side(_row(p, "side"))))
    for rk in (doc.get("positions") or {}):
        s, d = rk.split("|", 1)
        live_keys.add((s, d))
    trend_syms = {(str(o.get("symbol") or "").upper(), _side(o.get("side"))) for o in opens}
    same = {k for k in trend_syms if k in live_keys and k[1] == sd}
    for r in (doc.get("reservations") or {}).values():
        if is_trend_class(r.get("engine")) and _side(r.get("side")) == sd:
            same.add((str(r.get("symbol") or "").upper(), sd))
    if max_side > 0 and len(same) >= max_side:
        return f"TrendThrottle:same_side({sd}={len(same)}>={max_side})"
    if ep_pct > 0 and equity > 0:
        lost = _episode_loss(state_writer, opens, sd, now - ep_s)
        cap = equity * ep_pct
        if lost >= cap:
            return f"TrendThrottle:episode_loss({sd} {lost:.2f}>={cap:.2f})"
    return ""


# ---------------------------------------------------------------------------
# Admission / reservation lifecycle
# ---------------------------------------------------------------------------
def admit_new_risk(
    *,
    key: str,
    symbol: str,
    side: str,
    engine: str,
    planned_risk: float,
    state_writer: Any,
    state_dir: Path | str | None,
    now: float | None = None,
    qty: float = 0.0,
    entry: float = 0.0,
    stop: float = 0.0,
    allowed: float = 0.0,
) -> tuple[bool, str, Headroom]:
    """Atomic check-and-reserve. No await inside; one lock for every engine."""
    ts = float(now if now is not None else time.time())
    k = str(key or "").strip()
    if not k:
        return False, "RiskBudget:NO_KEY", Headroom(False, "NO_KEY")
    with _LOCK:
        try:
            doc = _load(state_dir)
        except Exception as e:
            return False, f"RiskBudget:{e}", Headroom(False, str(e))
        view = compute_headroom(state_writer, state_dir, doc=doc, exclude=k, now=ts)
        blocked = view.block_reason()
        if blocked:
            return False, blocked, view
        risk = max(0.0, float(planned_risk or 0.0))
        if risk <= 0:
            return False, "RiskBudget:PLANNED_RISK_UNKNOWN", view
        if view.equity <= view.kill_line + view.buffer:
            return False, f"PortfolioHeadroom:KILL_LINE({view.summary()})", view
        if headroom_gates_size() and risk > view.headroom + 1e-9:
            return False, f"PortfolioHeadroom({risk:.2f}>{max(view.headroom, 0.0):.2f}|{view.summary()})", view
        trend = is_trend_class(engine)
        if trend:
            why = trend_throttle_reason(doc, state_writer, symbol=symbol, side=side, equity=view.equity, now=ts)
            if why:
                return False, why, view
        doc["reservations"][k] = {
            "symbol": str(symbol or "").upper(),
            "side": _side(side),
            "engine": str(engine or "").upper(),
            "risk_usd": float(risk),
            "planned": float(risk),
            "allowed": float(allowed or risk),
            "qty": abs(float(qty or 0.0)),
            "entry": float(entry or 0.0),
            "stop": float(stop or 0.0),
            "filled": 0.0,
            "status": ST_RESERVED,
            "created": ts,
            "updated": ts,
        }
        if trend:
            doc["trend_opens"].append({"key": k, "symbol": str(symbol or "").upper(), "side": _side(side), "ts": ts})
            keep_s = _trend_limits()[3]
            doc["trend_opens"] = [o for o in doc["trend_opens"] if ts - float(o.get("ts") or 0.0) < keep_s]
        try:
            _save(state_dir, doc)
        except Exception as e:
            logger.error("risk_budget reservation not persisted key=%s: %s", k, e)
            return False, "RiskBudget:LEDGER_WRITE_FAILED", view
        view.reserved += risk
        view.headroom -= risk
        return True, "OK", view


def rekey_reservation(state_dir: Path | str | None, old: str, new: str) -> bool:
    if not old or not new or old == new:
        return True
    try:
        with _LOCK:
            doc = _load(state_dir)
            r = doc["reservations"].get(old)
            if r is None or str(r.get("status") or "") != ST_RESERVED:
                return False
            doc["reservations"].pop(old, None)
            doc["reservations"][new] = r
            for o in doc.get("trend_opens") or []:
                if o.get("key") == old:
                    o["key"] = new
            _save(state_dir, doc)
        return True
    except Exception as e:
        logger.error("risk_budget rekey failed %s -> %s: %s", old, new, e)
        return False


def mark_reservation(
    state_dir: Path | str | None,
    key: str,
    status: str,
    *,
    risk_usd: float | None = None,
    now: float | None = None,
) -> bool:
    """False = not persisted. A caller about to submit must then not submit.

    SUBMITTED is a compare-and-set from RESERVED: a reservation the expiry sweep
    already revoked (removed) can never be submitted afterwards.
    """
    ts = float(now if now is not None else time.time())
    try:
        with _LOCK:
            doc = _load(state_dir)
            r = doc["reservations"].get(str(key or ""))
            if r is None:
                return False
            if status == ST_SUBMITTED and str(r.get("status") or "") != ST_RESERVED:
                return False
            r["status"] = str(status)
            r["updated"] = ts
            if status == ST_SUBMITTED:
                r["submitted"] = ts
            if risk_usd is not None and float(risk_usd) > 0:
                r["risk_usd"] = float(risk_usd)
            _save(state_dir, doc)
        return True
    except Exception as e:
        logger.error("risk_budget mark %s failed key=%s: %s", status, key, e)
        return False


def release_reserved_unsent(
    state_dir: Path | str | None,
    *,
    symbol: str,
    side: str,
    keys: list[str],
) -> list[str]:
    """Drop RESERVED keys for an intent that was never sent.

    SUBMITTED, UNKNOWN and FILLED stay on the reconcile path. Keys that are
    not in ``keys`` are left alone, including another coin's reservation.
    """
    wanted = {str(k or "").strip() for k in keys if str(k or "").strip()}
    if not wanted:
        return []
    sym = str(symbol or "").upper()
    sd = _side(side)
    released: list[str] = []
    try:
        with _LOCK:
            doc = _load(state_dir)
            for key in list(wanted):
                row = doc["reservations"].get(key)
                if row is None:
                    continue
                if str(row.get("status") or "") != ST_RESERVED:
                    continue
                if str(row.get("symbol") or "").upper() != sym:
                    continue
                if _side(row.get("side")) != sd:
                    continue
                doc["reservations"].pop(key, None)
                released.append(key)
            if released:
                _save(state_dir, doc)
    except Exception as e:
        logger.error("risk_budget release unsent failed symbol=%s: %s", sym, e)
        return []
    for key in released:
        logger.info("risk_budget release unsent key=%s symbol=%s", key, sym)
    return released


def release_reservation(state_dir: Path | str | None, key: str, *, why: str) -> bool:
    """Only for an authoritative no-fill outcome: reject ACK or never submitted."""
    try:
        with _LOCK:
            doc = _load(state_dir)
            r = doc["reservations"].pop(str(key or ""), None)
            if r is None:
                return False
            if why == "ORDER_REJECTED":
                doc["trend_opens"] = [o for o in doc.get("trend_opens") or [] if o.get("key") != key]
            _save(state_dir, doc)
    except Exception as e:
        logger.error("risk_budget release failed key=%s why=%s: %s", key, why, e)
        return False
    logger.info("risk_budget release key=%s symbol=%s why=%s risk=%.4f", key, r.get("symbol"), why, _f(r.get("risk_usd")))
    return True


def transfer_fill(
    state_dir: Path | str | None,
    key: str,
    *,
    filled_qty: float,
    avg_price: float,
    done: bool,
    stop: float = 0.0,
    now: float | None = None,
) -> dict[str, Any]:
    """Atomically move the filled part of an order from its reservation into the book.

    ``filled_qty`` is the order's cumulative executed quantity, so replays and
    duplicate events are idempotent. ``done`` = the order can no longer fill.
    """
    ts = float(now if now is not None else time.time())
    out: dict[str, Any] = {"ok": False, "moved": 0.0, "over_budget": False, "actual_risk": 0.0}
    try:
        with _LOCK:
            doc = _load(state_dir)
            r = doc["reservations"].get(str(key or ""))
            if r is None:
                out["ok"] = True
                out["why"] = "NO_RESERVATION"
                return out
            sym = str(r.get("symbol") or "").upper()
            sd = _side(r.get("side"))
            rk = _rk(sym, sd)
            if float(stop or 0.0) > 0:
                r["stop"] = float(stop)
            filled = max(0.0, abs(float(filled_qty or 0.0)))
            px = float(avg_price or 0.0) if float(avg_price or 0.0) > 0 else _f(r.get("entry"))
            row = doc["positions"].get(rk)
            if row is None and filled > 0:
                row = {
                    "symbol": sym,
                    "side": sd,
                    "qty": 0.0,
                    "avg": 0.0,
                    "desired_stop": _f(r.get("stop")),
                    "lifecycle_start": ts,
                    "opened_by": str(key),
                    "sources": {},
                    "created": ts,
                    "updated": ts,
                    "qty_ts": ts,
                }
                doc["positions"][rk] = row
            if row is not None:
                prev = _f((row.get("sources") or {}).get(key))
                delta = max(0.0, filled - prev)
                if delta > 0:
                    q0 = _f(row.get("qty"))
                    row["avg"] = ((_f(row.get("avg")) * q0) + px * delta) / (q0 + delta) if (q0 + delta) > 0 else px
                    row["qty"] = q0 + delta
                    row.setdefault("sources", {})[str(key)] = filled
                    row["updated"] = ts
                    row["qty_ts"] = ts
                    row.pop("flat_seen", None)
                    row.pop("close_ev", None)
                    if _f(r.get("stop")) > 0:
                        row["desired_stop"] = _f(r.get("stop"))
                    out["moved"] = delta
            stop = _f(r.get("stop"))
            actual = filled_risk_usd(px, stop, filled) if stop > 0 else 0.0
            out["actual_risk"] = actual
            allowed = _f(r.get("allowed"))
            if filled > 0 and allowed > 0 and actual > allowed * (1.0 + 1e-6) + 1e-9:
                out["over_budget"] = True
                doc["breaches"][f"{rk}|{key}"] = {
                    "row": rk,
                    "key": str(key),
                    "actual": actual,
                    "allowed": allowed,
                    "fill_px": px,
                    "stop": stop,
                    "qty": filled,
                    "ts": ts,
                }
            if done:
                doc["reservations"].pop(str(key), None)
            else:
                planned = _f(r.get("planned")) or _f(r.get("risk_usd"))
                q = _f(r.get("qty"))
                frac = min(1.0, filled / q) if q > 0 else 0.0
                r["filled"] = filled
                r["risk_usd"] = max(0.0, planned * (1.0 - frac))
                r["updated"] = ts
            _save(state_dir, doc)
            out["ok"] = True
    except Exception as e:
        logger.error("risk_budget transfer failed key=%s: %s", key, e)
        out["why"] = str(e)
        return out
    if out["over_budget"]:
        logger.error(
            "risk_budget BREACH key=%s actual=%.4f allowed=%.4f — new risk blocked until the position is gone",
            key,
            out["actual_risk"],
            _f(r.get("allowed")),
        )
    return out


def _intent_inflight(symbol: str, now: float) -> bool:
    try:
        from engine.live.order_intent import symbol_has_inflight_open

        return bool(symbol_has_inflight_open(symbol, now=now))
    except Exception:
        return True


def settle_grace_s() -> float:
    return max(30.0, _env_float("V5_RISK_SETTLE_GRACE_S", 120.0))


def breach_clear_tol_pct() -> float:
    """Relative slack when a full covering stop is exchange-confirmed.

    Fill price / fee / slip rounding can leave actual a few cents over ``allowed``.
    Without slack, BREACH_OPEN latches and blocks *all* new risk until the position
    is gone — the live book can look "stuck" for hours with signals still granting.
    """
    return max(0.0, _env_float("V5_RISK_BREACH_CLEAR_TOL_PCT", 0.03))


def breach_clear_tol_usd() -> float:
    return max(0.0, _env_float("V5_RISK_BREACH_CLEAR_TOL_USD", 0.25))


def _clear_covered_breaches(doc: dict, rk: str, side: str, qty: float, avg: float, note: dict) -> list[str]:
    """A breach ends once an exchange-confirmed stop covering the whole row bounds its loss within the
    allowance (plus a small fee/slippage tolerance). Stops only tighten, so the bound cannot widen afterwards."""
    keys = [b for b, v in doc["breaches"].items() if str((v or {}).get("row")) == rk]
    if not keys:
        return []
    trig = _f(note.get("trigger"))
    covering = note.get("status") == STOP_CONFIRMED and trig > 0 and (
        bool(note.get("close_all")) or _f(note.get("covered")) + 1e-12 >= qty * 0.999
    )
    if not covering or qty <= 0 or avg <= 0:
        return []
    loss = max(0.0, avg - trig) if side == "LONG" else max(0.0, trig - avg)
    risk = qty * (loss + avg * taker_fee() + trig * (taker_fee() + stop_slippage()))
    tol_pct = breach_clear_tol_pct()
    tol_usd = breach_clear_tol_usd()
    cleared = []
    for bk in keys:
        allowed = _f(doc["breaches"][bk].get("allowed"))
        if allowed <= 0:
            continue
        limit = max(allowed * (1.0 + tol_pct), allowed + tol_usd)
        if risk <= limit + 1e-9:
            doc["breaches"].pop(bk, None)
            cleared.append(bk)
            logger.warning(
                "risk_budget BREACH cleared key=%s: confirmed stop %.8g covers qty=%.8g, "
                "risk=%.4f <= allowed=%.4f (limit=%.4f tol_pct=%.3f tol_usd=%.2f)",
                bk, trig, qty, risk, allowed, limit, tol_pct, tol_usd,
            )
    return cleared


def sync_risk_book(
    state_writer: Any,
    state_dir: Path | str | None,
    *,
    open_orders: Any,
    algo_orders: Any,
    hedge: bool | None,
    now: float | None = None,
) -> dict[str, Any]:
    """Heartbeat: confirm stops, adopt/resize rows, drop rows only after equity caught up."""
    ts = float(now if now is not None else time.time())
    out: dict[str, Any] = {"adopted": [], "shrunk": [], "dropped": [], "released": [], "breach_cleared": []}
    st = getattr(state_writer, "_state", None)
    if st is None or str(getattr(st, "positions_book_status", "") or "") != "AUTHORITATIVE":
        return out
    bal_ts = _f(getattr(getattr(st, "balance", None), "timestamp", 0.0))
    book_ts = _f(getattr(st, "positions_book_ts", 0.0)) or ts
    with _LOCK:
        try:
            doc = _load(state_dir)
        except Exception as e:
            out["error"] = str(e)
            return out
        rows = doc["positions"]
        note_book_stops(
            state_writer,
            open_orders,
            algo_orders,
            hedge=hedge,
            now=ts,
            lifecycles={k: _f(v.get("lifecycle_start")) for k, v in rows.items()},
        )
        live: dict[str, Any] = {}
        for p in dict(getattr(st, "exchange_positions", {}) or {}).values():
            if abs(_f(_row(p, "quantity"))) > 0:
                live[_rk(_row(p, "symbol"), _row(p, "side"))] = p
        # An order still owned by its reservation: its fill reaches the row
        # only through transfer_fill, never by adopting the live quantity.
        busy_sides = {
            _rk(r.get("symbol"), r.get("side"))
            for r in doc["reservations"].values()
            if str(r.get("status") or "") in {ST_SUBMITTED, ST_UNKNOWN, ST_FILLED}
        }
        for rk, p in live.items():
            sym, sd = rk.split("|", 1)
            qty = abs(_f(_row(p, "quantity")))
            entry = _f(_row(p, "entry_price"))
            row = rows.get(rk)
            busy = rk in busy_sides
            if row is None and busy:
                continue
            if row is None:
                row = {
                    "symbol": sym,
                    "side": sd,
                    "qty": qty,
                    "avg": entry,
                    "desired_stop": 0.0,
                    "lifecycle_start": 0.0,
                    "opened_by": "ADOPTED",
                    "sources": {},
                    "created": ts,
                    "updated": ts,
                    "qty_ts": ts,
                }
                rows[rk] = row
                out["adopted"].append(rk)
            elif qty > _f(row.get("qty")) + 1e-12:
                if not busy:
                    row["qty"] = qty
                    row["avg"] = entry or _f(row.get("avg"))
                    row["qty_ts"] = ts
                    row.pop("close_ev", None)
                row.pop("shrink_seen", None)
            elif qty < _f(row.get("qty")) - 1e-12:
                seen = _f(row.get("shrink_seen"))
                if busy or book_ts <= _f(row.get("updated")) + 1.0:
                    row.pop("shrink_seen", None)
                elif seen <= 0:
                    row["shrink_seen"] = book_ts
                elif book_ts > seen and (
                    _close_evidence_ok(row, _f(row.get("qty")) - qty, bal_ts=bal_ts, book_ts=book_ts)
                    or _observation_settled(seen, book_ts=book_ts, bal_ts=bal_ts)
                ):
                    proved = _close_evidence_ok(row, _f(row.get("qty")) - qty, bal_ts=bal_ts, book_ts=book_ts)
                    row["qty"] = qty
                    row["avg"] = entry or _f(row.get("avg"))
                    row["qty_ts"] = (
                        _f((row.get("close_ev") or {}).get("last_ms")) / 1000.0 if proved else book_ts
                    )
                    row.pop("shrink_seen", None)
                    row.pop("close_ev", None)
                    out["shrunk"].append(rk)
            else:
                row.pop("shrink_seen", None)
            row.pop("flat_seen", None)
            note = confirmed_stop(sym, sd, now=ts)
            mark = _f(_row(p, "mark_price")) or entry
            row["last_mark"] = mark
            row["stop_status"] = str(note.get("status") or STOP_UNKNOWN)
            row["stop_trigger"] = _f(note.get("trigger"))
            row["stop_covered"] = _f(note.get("covered"))
            row["stop_close_all"] = bool(note.get("close_all"))
            row["stop_ts"] = _f(note.get("ts"))
            row["seen"] = book_ts
            if not busy:
                out["breach_cleared"].extend(_clear_covered_breaches(doc, rk, sd, qty, _f(row.get("avg")) or entry, note))
        for rk in [k for k in rows if k not in live]:
            row = rows[rk]
            sym = rk.split("|", 1)[0]
            if rk in busy_sides or _intent_inflight(sym, ts):
                continue
            if book_ts <= _f(row.get("updated")) + 1.0:
                continue
            seen = _f(row.get("flat_seen"))
            if seen <= 0:
                row["flat_seen"] = book_ts
                continue
            # Two distinct flat snapshots and a balance taken after the first.
            # Fills are not required: they can be short of a stacked ledger qty.
            if book_ts > seen and (
                _close_evidence_ok(row, _f(row.get("qty")), bal_ts=bal_ts, book_ts=book_ts)
                or _observation_settled(seen, book_ts=book_ts, bal_ts=bal_ts)
            ):
                rows.pop(rk, None)
                for bk in [b for b, v in doc["breaches"].items() if str((v or {}).get("row")) == rk]:
                    doc["breaches"].pop(bk, None)
                out["dropped"].append(rk)
        grace = settle_grace_s()
        for key, r in list(doc["reservations"].items()):
            if str(r.get("status") or "") != ST_RESERVED:
                continue
            if ts - _f(r.get("created"), ts) < grace:
                continue
            if _intent_inflight(str(r.get("symbol") or ""), ts):
                continue
            doc["reservations"].pop(key, None)
            out["released"].append(f"{key}:NEVER_SUBMITTED")
        try:
            _save(state_dir, doc)
        except Exception as e:
            out["error"] = str(e)
    for k in ("adopted", "shrunk", "dropped", "released"):
        for item in out[k]:
            logger.info("risk_book %s %s", k, item)
    return out


def equity_settle_s() -> float:
    return max(0.0, _env_float("V5_RISK_EQUITY_SETTLE_S", 3.0))


def _qty_ts(row: dict[str, Any]) -> float:
    return _f(row.get("qty_ts")) or _f(row.get("updated")) or _f(row.get("created"))


def _evidence_origin_s(row: dict[str, Any]) -> float:
    """Where a close-fill search may start.

    A flat row has to account for every slice. ``qty_ts`` jumps forward on each
    add, so a search that starts there cannot see the earlier slice's close and
    the row can never be proven flat. A shrink only has to explain the quantity
    that disappeared after the last add, so it still starts at ``qty_ts``.
    """
    if _f(row.get("flat_seen")) > 0:
        return _f(row.get("lifecycle_start")) or _f(row.get("created")) or _qty_ts(row)
    return _qty_ts(row)


def _close_evidence_ok(row: dict[str, Any], need_qty: float, *, bal_ts: float, book_ts: float) -> bool:
    """Closing fills cover ``need_qty`` and both snapshots were taken after the last of them."""
    ev = row.get("close_ev") or {}
    if need_qty <= 0 or _f(ev.get("qty")) + 1e-12 < need_qty * 0.999:
        return False
    last = _f(ev.get("last_ms")) / 1000.0
    return last > 0 and bal_ts >= last + equity_settle_s() and book_ts > last


async def _user_trades_since(client: Any, symbol: str, start_ms: int) -> list[dict[str, Any]]:
    """All user trades at or after ``start_ms``. One page is not the whole lifecycle."""
    pages = max(1, int(_env_float("V5_RISK_CLOSE_EVIDENCE_PAGES", 5)))
    out: list[dict[str, Any]] = []
    seen: set[int] = set()
    from_id: int | None = None
    for _ in range(pages):
        if from_id is None:
            batch = await client.get_user_trades(symbol, limit=1000, start_time_ms=start_ms)
        else:
            batch = await client.get_user_trades(symbol, limit=1000, from_id=from_id)
        batch = list(batch or [])
        max_id = 0
        for t in batch:
            tid = order_id_int(t.get("id"))
            if tid and tid in seen:
                continue
            if tid:
                seen.add(tid)
                max_id = max(max_id, tid)
            t_ms = int(_f(t.get("time")))
            if start_ms > 0 and t_ms > 0 and t_ms < start_ms:
                continue
            out.append(t)
        if len(batch) < 1000 or max_id <= 0:
            break
        from_id = max_id + 1
    return out


async def collect_close_evidence(
    client: Any,
    state_dir: Path | str | None,
    *,
    now: float | None = None,
    max_queries: int = 4,
) -> list[str]:
    """Rows seen flat or shrinking: fetch the closing fills (qty, fee, realized PnL)."""
    ts = float(now if now is not None else time.time())
    try:
        with _LOCK:
            doc = _load(state_dir)
    except Exception:
        return []
    todo = [
        (k, dict(v)) for k, v in doc["positions"].items()
        if _f(v.get("flat_seen")) > 0 or _f(v.get("shrink_seen")) > 0
    ]
    hedge = getattr(client, "hedge_mode", None)
    found: dict[str, dict[str, Any]] = {}
    out: list[str] = []
    for rk, row in todo[: max(1, int(max_queries))]:
        sym, sd = rk.split("|", 1)
        start_ms = int(max(0.0, _evidence_origin_s(row) - 5.0) * 1000)
        try:
            trades = await _user_trades_since(client, sym, start_ms)
        except Exception as e:
            out.append(f"{rk}:TRADES_UNKNOWN:{type(e).__name__}")
            continue
        close_side = "SELL" if sd == "LONG" else "BUY"
        qty = fee = pnl = 0.0
        last_ms = 0
        for t in trades or []:
            if str(t.get("side") or "").upper() != close_side:
                continue
            ps = str(t.get("positionSide") or "BOTH").upper()
            if (hedge is True and ps != sd) or (hedge is not True and ps not in {"BOTH", sd}):
                continue
            qty += abs(_f(t.get("qty")))
            fee += abs(_f(t.get("commission")))
            pnl += _f(t.get("realizedPnl"))
            last_ms = max(last_ms, int(_f(t.get("time"))))
        found[rk] = {"qty": qty, "fee": fee, "pnl": pnl, "last_ms": last_ms, "checked": ts, "trades": len(trades or [])}
        out.append(f"{rk}:closed_qty={qty:.8f}")
    if found:
        try:
            with _LOCK:
                doc = _load(state_dir)
                for rk, ev in found.items():
                    if rk in doc["positions"]:
                        doc["positions"][rk]["close_ev"] = ev
                _save(state_dir, doc)
        except Exception as e:
            logger.error("risk_budget close evidence not recorded: %s", e)
    return out


def unknown_evidence_s() -> float:
    return max(120.0, _env_float("V5_RISK_UNKNOWN_EVIDENCE_S", 900.0))


def _opening_trade(t: dict[str, Any], side: str, hedge: bool | None) -> bool:
    s = str(t.get("side") or "").upper()
    want = "BUY" if side == "LONG" else "SELL"
    if s != want:
        return False
    ps = str(t.get("positionSide") or "BOTH").upper()
    if hedge is True:
        return ps == side
    return ps in {"BOTH", side}


async def no_fill_evidence(
    client: Any,
    *,
    key: str,
    r: dict[str, Any],
    state_writer: Any,
    doc: dict[str, Any],
    now: float,
) -> tuple[bool, list[str], dict[str, Any]]:
    """Can an order the exchange says does not exist be proven never filled?

    Closed only when every check passes: the evidence window has elapsed, the
    identity is absent from order history, no opening fill on this side is left
    unattributed, and the account position did not grow beyond what the ledger
    already owns. Anything else stays open.
    """
    sym = str(r.get("symbol") or "").upper()
    sd = _side(r.get("side"))
    since = _f(r.get("submitted") or r.get("created"), now)
    start_ms = int(max(0.0, since - 60.0) * 1000)
    open_why: list[str] = []
    detail: dict[str, Any] = {"ts": now, "since": since}
    if now - since < unknown_evidence_s():
        open_why.append("EVIDENCE_WINDOW")
    known_ids: set[int] = set()
    try:
        orders = await client.get_all_orders(sym, limit=200, start_time_ms=start_ms)
        for o in orders or []:
            if str(o.get("clientOrderId") or "") == key:
                open_why.append("IDENTITY_IN_HISTORY")
            known_ids.add(order_id_int(o.get("orderId")))
        detail["orders_seen"] = len(orders or [])
    except Exception as e:
        open_why.append(f"ORDER_HISTORY_UNKNOWN:{type(e).__name__}")
    hedge = getattr(client, "hedge_mode", None)
    try:
        trades = await client.get_user_trades(sym, limit=500, start_time_ms=start_ms)
        stray = [
            t for t in trades or []
            if _opening_trade(t, sd, hedge) and order_id_int(t.get("orderId")) not in known_ids
        ]
        detail["unattributed_fills"] = len(stray)
        if stray:
            open_why.append("UNATTRIBUTED_FILL")
    except Exception as e:
        open_why.append(f"TRADES_UNKNOWN:{type(e).__name__}")
    st = getattr(state_writer, "_state", None)
    if st is None or str(getattr(st, "positions_book_status", "") or "") != "AUTHORITATIVE":
        open_why.append("BOOK_UNKNOWN")
    elif _f(getattr(st, "positions_book_ts", 0.0)) <= since:
        open_why.append("BOOK_OLDER_THAN_SUBMIT")
    else:
        rk = _rk(sym, sd)
        live = 0.0
        for p in dict(getattr(st, "exchange_positions", {}) or {}).values():
            if _rk(_row(p, "symbol"), _row(p, "side")) == rk:
                live = max(live, abs(_f(_row(p, "quantity"))))
        owned = _f((doc.get("positions") or {}).get(rk, {}).get("qty"))
        owned += sum(
            _f(o.get("filled")) for k, o in (doc.get("reservations") or {}).items()
            if k != key and _rk(o.get("symbol"), o.get("side")) == rk
        )
        detail["live_qty"] = live
        detail["owned_qty"] = owned
        if live > owned * (1.0 + 1e-6) + 1e-12:
            open_why.append("POSITION_UNEXPLAINED")
    return (not open_why), open_why, detail


def _note_evidence(state_dir: Path | str | None, key: str, ev: dict[str, Any]) -> None:
    try:
        with _LOCK:
            doc = _load(state_dir)
            r = doc["reservations"].get(key)
            if r is None:
                return
            r["evidence"] = ev
            r["not_found_count"] = int(r.get("not_found_count") or 0) + 1
            _save(state_dir, doc)
    except Exception as e:
        logger.error("risk_budget evidence not recorded key=%s: %s", key, e)


async def reconcile_reservations(
    client: Any,
    state_dir: Path | str | None,
    *,
    state_writer: Any = None,
    now: float | None = None,
    max_queries: int = 4,
) -> list[str]:
    """Submitted / unknown orders: ask the exchange.

    A found order moves its executed quantity into the book; a terminal one ends
    the reservation. "Order does not exist" (-2013) proves nothing by itself for
    a submitted order: the reservation stays until ``no_fill_evidence`` closes.
    """
    ts = float(now if now is not None else time.time())
    try:
        with _LOCK:
            doc = _load(state_dir)
    except Exception:
        return []
    min_age = max(0.0, _env_float("V5_RISK_RECONCILE_MIN_AGE_S", 10.0))
    todo = [
        (k, dict(r))
        for k, r in doc["reservations"].items()
        if str(r.get("status") or "") in {ST_SUBMITTED, ST_UNKNOWN, ST_FILLED}
        and not str(k).startswith("PENDING|")
        and ts - _f(r.get("submitted") or r.get("created"), ts) >= min_age
    ]
    todo.sort(key=lambda kv: _f(kv[1].get("submitted") or kv[1].get("created")))
    out: list[str] = []
    for key, r in todo[: max(1, int(max_queries))]:
        sym = str(r.get("symbol") or "").upper()
        try:
            resp = await client.query_order(sym, client_order_id=key)
        except Exception as e:
            code = getattr(e, "code", None)
            if code != -2013:
                out.append(f"{key}:QUERY_FAILED:{code if code is not None else type(e).__name__}")
                continue
            closed, open_why, detail = await no_fill_evidence(
                client, key=key, r=r, state_writer=state_writer, doc=doc, now=ts,
            )
            ev = {**detail, "closed": closed, "open": open_why}
            if closed and int(r.get("not_found_count") or 0) >= 1:
                if release_reservation(state_dir, key, why="EVIDENCE_CLOSED_NO_FILL"):
                    out.append(f"{key}:EVIDENCE_CLOSED_NO_FILL")
                continue
            _note_evidence(state_dir, key, ev)
            out.append(f"{key}:NOT_FOUND_EVIDENCE_OPEN:{','.join(open_why) or 'NEED_SECOND_MISS'}")
            if "EVIDENCE_WINDOW" not in open_why:
                logger.warning("risk_budget ALERT key=%s symbol=%s not found but evidence open: %s", key, sym, open_why)
            continue
        status = str(resp.get("status") or "").upper()
        res = transfer_fill(
            state_dir,
            key,
            filled_qty=_f(resp.get("executedQty")),
            avg_price=_f(resp.get("avgPrice")),
            done=status in ORDER_TERMINAL,
            now=ts,
        )
        out.append(f"{key}:{status}:moved={res.get('moved', 0.0):.8f}")
    for item in out:
        logger.info("risk_budget reconcile %s", item)
    return out
