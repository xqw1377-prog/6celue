"""Aligned-hold trail skips, bound to one position lifecycle.

A skip row is not an exit. Exit intent, exchange fill, verification, and void
are separate rows and only join the lifecycle that recorded the skip.
"""
from __future__ import annotations

import hashlib
import json
import time
from pathlib import Path
from typing import Any


def lifecycle_id_of(pos: Any) -> str:
    """Stable id for this position object. A later position does not reuse it."""
    if pos is None:
        return ""
    cur = str(getattr(pos, "position_lifecycle_id", "") or "").strip()
    if cur:
        return cur
    side = getattr(pos, "side", "")
    side_s = str(getattr(side, "value", side) or "")
    ident = "|".join(
        [
            side_s,
            str(getattr(pos, "entry_bar", "") or ""),
            str(getattr(pos, "entry_price", "") or ""),
            str(getattr(pos, "entry_time", "") or ""),
        ]
    )
    setattr(pos, "position_lifecycle_id", ident)
    return ident


def _guard_view() -> dict[str, str]:
    program = ""
    snap = None
    try:
        from engine.orthogonal.directional_guard import P0_VERSION, last_directional_guard

        program = str(P0_VERSION or "")
        snap = last_directional_guard()
    except Exception:
        snap = None
    state = str(getattr(snap, "guard_state", "") or "") if snap is not None else ""
    reason = str(getattr(snap, "block_reason", "") or "") if snap is not None else ""
    lean = str(getattr(snap, "mr_lean", "") or "") if snap is not None else ""
    blocked = str(getattr(snap, "blocked_side", "") or "") if snap is not None else ""
    direction = str(getattr(snap, "market_direction", "") or "") if snap is not None else ""
    blob = "|".join((state, reason, lean, blocked, direction))
    decision = hashlib.sha1(blob.encode("utf-8")).hexdigest()[:16] if blob.strip("|") else ""
    ident = {"guard_snapshot_id": "unknown", "decision_produced_at": 0.0, "decision_data_ts_ms": 0}
    try:
        from engine.orthogonal.directional_guard import DirectionalGuardManager

        raw = DirectionalGuardManager.get().decision_identity()
        if isinstance(raw, dict):
            ident = raw
    except Exception:
        pass
    return {
        "guard_state": state,
        "guard_program_version": program,
        "guard_decision_version": decision,
        "guard_snapshot_id": str(ident.get("guard_snapshot_id") or "unknown"),
        "decision_produced_at": float(ident.get("decision_produced_at") or 0.0),
        "decision_data_ts_ms": int(ident.get("decision_data_ts_ms") or 0),
        "block_reason": reason,
        "mr_lean": lean,
    }


def _bias() -> str:
    try:
        from engine.orthogonal.directional_guard import live_open_bias_side

        return str(live_open_bias_side() or "")
    except Exception:
        return ""


def _protection_view(trader: Any, pos: Any, side: str) -> dict[str, Any]:
    """Record coverage. A partial price is not an exchange stop for the whole position."""
    coin = str(getattr(trader, "coin", "") or "")
    symbol = coin if coin.endswith("USDT") else (f"{coin}USDT" if coin else "")
    note: dict[str, Any] = {}
    if symbol and side:
        try:
            from engine.live.portfolio_risk_budget import confirmed_stop

            raw = confirmed_stop(symbol, side)
            if isinstance(raw, dict):
                note = raw
        except Exception:
            note = {}
    status = str(note.get("status") or "UNKNOWN").upper()
    if bool(note.get("stale")):
        status = "STALE"
    if status not in {"CONFIRMED", "PARTIAL", "UNKNOWN", "STALE", "NONE"}:
        status = "UNKNOWN"
    try:
        price = float(note.get("trigger") or 0.0)
    except (TypeError, ValueError):
        price = 0.0
    try:
        covered = float(note.get("covered") or 0.0)
    except (TypeError, ValueError):
        covered = 0.0
    try:
        held = float(getattr(pos, "position_qty", 0.0) or 0.0)
    except (TypeError, ValueError):
        held = 0.0
    full = status == "CONFIRMED" and price > 0
    return {
        "protection_status": status,
        "protection_covered_qty": covered if covered > 0 else None,
        "protection_position_qty": held if held > 0 else None,
        "protection_price": price if price > 0 else None,
        "protection_confirmed_at": note.get("ts"),
        "protection_full": full,
        "exchange_stop": price if full else None,
    }


def _book(trader: Any) -> dict[str, dict[str, Any]]:
    book = getattr(trader, "_hold_trail_book", None)
    if not isinstance(book, dict):
        book = {}
        trader._hold_trail_book = book
    return book


def _append(state_dir: Any, row: dict[str, Any]) -> bool:
    if not state_dir:
        return False
    path = Path(state_dir) / "aligned_hold_trail_skip.jsonl"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
        return True
    except Exception:
        return False


def note_dynamic_trail_skip(
    trader: Any,
    *,
    reason: str,
    mark_price: float = 0.0,
    now: float | None = None,
) -> None:
    """Record a skip. The throttle clock moves only when a row is written."""
    pos = getattr(trader, "_position", None)
    if pos is None:
        return
    life = lifecycle_id_of(pos)
    if not life:
        return
    side = getattr(pos, "side", "")
    side_s = str(getattr(side, "value", side) or "")
    entry = float(getattr(pos, "entry_price", 0.0) or 0.0)
    local_stop = float(getattr(pos, "stop_loss", 0.0) or 0.0)
    dist = float(getattr(pos, "risk_distance", 0.0) or 0.0)
    best_r = float(getattr(pos, "best_r", 0.0) or 0.0)
    mark = float(mark_price or 0.0)
    mark_r = 0.0
    if entry > 0 and dist > 1e-12 and mark > 0:
        mark_r = (mark - entry) / dist if side_s == "LONG" else (entry - mark) / dist
    guard = _guard_view()
    ts = float(now if now is not None else time.time())
    row = {
        "kind": "skip",
        "ts": ts,
        "position_lifecycle_id": life,
        "coin": str(getattr(trader, "coin", "") or ""),
        "side": side_s,
        "reason": str(reason or ""),
        "entry": entry,
        "local_stop": local_stop,
        "lifecycle_link": str(getattr(pos, "lifecycle_link", "") or ""),
        "decision_read_at": ts,
        **_protection_view(trader, pos, side_s),
        "best_r": best_r,
        "mark": mark,
        "mark_r": mark_r,
        "portfolio_bias": _bias(),
        **guard,
    }
    book = _book(trader)
    prev = book.get(life) or {}
    last_disk = float(prev.get("disk_ts") or 0.0)
    same = (
        str(prev.get("reason") or "") == row["reason"]
        and abs(float(prev.get("local_stop") or 0.0) - local_stop) < 1e-12
        and str(prev.get("guard_decision_version") or "") == row["guard_decision_version"]
        and last_disk > 0
        and ts - last_disk < 60.0
    )
    if same:
        prev["mark"] = mark
        prev["mark_r"] = mark_r
        prev["best_r"] = best_r
        prev["ts"] = ts
        book[life] = prev
        trader._hold_trail_active_id = life
        return
    if _append(getattr(trader, "_state_dir", None), row):
        row["disk_ts"] = ts
    else:
        row["disk_ts"] = last_disk
    book[life] = row
    trader._hold_trail_active_id = life


def _emit_stage(
    trader: Any,
    *,
    lifecycle_id: str,
    stage: str,
    exit_reason: str = "",
    pnl_r: float | None = 0.0,
    now: float | None = None,
    extra: dict[str, Any] | None = None,
) -> None:
    life = str(lifecycle_id or "").strip()
    if not life:
        return
    prev = _book(trader).get(life)
    if not isinstance(prev, dict) or not prev:
        return
    if str(prev.get("position_lifecycle_id") or "") != life:
        return
    ts = float(now if now is not None else time.time())
    row = dict(prev)
    row.pop("disk_ts", None)
    row["kind"] = str(stage or "")
    row["stage_ts"] = ts
    row["exit_reason"] = str(exit_reason or "")
    row["pnl_r"] = None if pnl_r is None else float(pnl_r)
    row["verified"] = stage == "verified"
    if extra:
        row.update(extra)
    _append(getattr(trader, "_state_dir", None), row)


def close_fill_attribution(sent_status: str, result: Any) -> dict[str, Any] | None:
    """Facts of this close request's own fill. A flat book is not a fill."""
    status = str(sent_status or "").upper()
    if status in {"REFUSED", "DEDUPED"} or result is None:
        return None
    if str(getattr(result, "error", "") or "").strip():
        return None
    order_status = str(getattr(result, "status", "") or "").upper()
    if order_status not in {"FILLED", "PARTIALLY_FILLED"}:
        return None
    try:
        qty = float(getattr(result, "executed_qty", 0.0) or 0.0)
    except (TypeError, ValueError):
        qty = 0.0
    if qty <= 1e-12:
        return None
    try:
        order_id = int(getattr(result, "order_id", 0) or 0)
    except (TypeError, ValueError):
        order_id = 0
    coid = str(getattr(result, "client_order_id", "") or "").strip()
    if order_id <= 0 and not coid:
        return None
    try:
        avg = float(getattr(result, "avg_price", 0.0) or 0.0)
    except (TypeError, ValueError):
        avg = 0.0
    return {
        "order_id": order_id,
        "client_order_id": coid,
        "fill_qty": qty,
        "avg_price": avg if avg > 0 else None,
        "order_status": order_status,
        "attribution_source": "strategy_exit",
    }


def note_hold_trail_exit(
    trader: Any,
    *,
    exit_reason: str,
    pnl_r: float,
    lifecycle_id: str = "",
    now: float | None = None,
) -> None:
    """Strategy exit intent. Not an exchange fill and not a verified close."""
    life = str(lifecycle_id or getattr(trader, "_hold_trail_active_id", "") or "").strip()
    _emit_stage(
        trader,
        lifecycle_id=life,
        stage="exit_intent",
        exit_reason=exit_reason,
        pnl_r=pnl_r,
        now=now,
    )
    if life and str(getattr(trader, "_hold_trail_active_id", "") or "") == life:
        trader._hold_trail_active_id = ""


def note_hold_trail_fill(
    trader: Any,
    *,
    lifecycle_id: str,
    exit_reason: str = "",
    pnl_r: float | None = None,
    now: float | None = None,
    order_id: int = 0,
    client_order_id: str = "",
    fill_qty: float = 0.0,
    avg_price: float | None = None,
    attribution_source: str = "",
) -> None:
    """A fill receipt. Unknown pnl stays null and is not stored as zero."""
    try:
        qty = float(fill_qty or 0.0)
    except (TypeError, ValueError):
        qty = 0.0
    coid = str(client_order_id or "").strip()
    if qty <= 1e-12 or (int(order_id or 0) <= 0 and not coid):
        return
    _emit_stage(
        trader,
        lifecycle_id=lifecycle_id,
        stage="fill",
        exit_reason=exit_reason,
        pnl_r=pnl_r,
        now=now,
        extra={
            "order_id": int(order_id or 0),
            "client_order_id": coid,
            "fill_qty": qty,
            "avg_price": avg_price if avg_price and float(avg_price) > 0 else None,
            "attribution_source": str(attribution_source or ""),
        },
    )


def note_hold_trail_unattributed(
    trader: Any,
    *,
    lifecycle_id: str,
    exit_reason: str = "",
    now: float | None = None,
    attribution_source: str = "unknown",
) -> None:
    """The book is flat and this request has no fill receipt."""
    _emit_stage(
        trader,
        lifecycle_id=lifecycle_id,
        stage="FLAT_UNATTRIBUTED",
        exit_reason=exit_reason,
        pnl_r=None,
        now=now,
        extra={"attribution_source": str(attribution_source or "unknown")},
    )


def note_hold_trail_verified(
    trader: Any,
    *,
    lifecycle_id: str,
    exit_reason: str = "",
    pnl_r: float | None = None,
    now: float | None = None,
    order_id: int = 0,
    client_order_id: str = "",
    fill_qty: float | None = None,
    avg_price: float | None = None,
    attribution_source: str = "",
) -> None:
    """Only after the exit auditor accepted the pending strategy exit."""
    extra: dict[str, Any] = {"attribution_source": str(attribution_source or "")}
    if int(order_id or 0) > 0:
        extra["order_id"] = int(order_id)
    if str(client_order_id or "").strip():
        extra["client_order_id"] = str(client_order_id).strip()
    if fill_qty is not None:
        extra["fill_qty"] = float(fill_qty)
    if avg_price is not None and float(avg_price) > 0:
        extra["avg_price"] = float(avg_price)
    _emit_stage(
        trader,
        lifecycle_id=lifecycle_id,
        stage="verified",
        exit_reason=exit_reason,
        pnl_r=pnl_r,
        now=now,
        extra=extra,
    )


def note_hold_trail_void(
    trader: Any,
    *,
    lifecycle_id: str,
    exit_reason: str = "",
    now: float | None = None,
) -> None:
    _emit_stage(
        trader,
        lifecycle_id=lifecycle_id,
        stage="void",
        exit_reason=exit_reason,
        now=now,
    )


def rebind_lifecycle(trader: Any, pos: Any, new_id: str) -> None:
    """Move a skip recorded before the exchange id exists onto that id."""
    new = str(new_id or "").strip()
    if pos is None or not new:
        return
    old = str(getattr(pos, "position_lifecycle_id", "") or "").strip()
    pos.position_lifecycle_id = new
    pos.lifecycle_link = "exchange_order"
    if not old or old == new:
        return
    book = _book(trader)
    row = book.pop(old, None)
    if isinstance(row, dict):
        row["position_lifecycle_id"] = new
        book[new] = row
    if str(getattr(trader, "_hold_trail_active_id", "") or "") == old:
        trader._hold_trail_active_id = new


def bind_adopted_lifecycle(trader: Any, agent: Any, *, side: str) -> str:
    """Link an adopted position to its open order, or mark the link unknown."""
    pos = getattr(trader, "_position", None)
    if pos is None:
        return ""
    want = str(side or "").upper()
    found = ""
    try:
        st = getattr(getattr(agent, "state_writer", None), "_state", None)
        rows = list(getattr(st, "execution_events", []) or []) if st is not None else []
    except Exception:
        rows = []
    closed: set[str] = set()
    for e in rows:
        if not isinstance(e, dict):
            continue
        if str(e.get("symbol") or "") != str(getattr(agent, "symbol", "") or ""):
            continue
        life = str(e.get("position_lifecycle_id") or e.get("client_order_id") or "").strip()
        if str(e.get("event") or "") in {"POSITION_CLOSED", "CLOSE_ORDER_UNKNOWN"} and life:
            closed.add(life)
    for e in reversed(rows):
        if not isinstance(e, dict):
            continue
        if str(e.get("symbol") or "") != str(getattr(agent, "symbol", "") or ""):
            continue
        if str(e.get("event") or "") != "ORDER_FILLED":
            continue
        if "market_open" not in str(e.get("reason") or ""):
            continue
        if want and str(e.get("side") or "").upper() not in {"", want}:
            continue
        life = str(e.get("position_lifecycle_id") or e.get("client_order_id") or "").strip()
        if life and life not in closed:
            found = life
            break
    if found:
        pos.position_lifecycle_id = found
        pos.lifecycle_link = "exchange_order"
        return found
    local = lifecycle_id_of(pos)
    if not str(local).startswith("unknown:"):
        local = "unknown:" + local
    pos.position_lifecycle_id = local
    pos.lifecycle_link = "unknown"
    return local


def isolate_lifecycle(trader: Any, *, reason: str, lifecycle_id: str = "") -> None:
    """Drop the previous hold's skip so the next position cannot inherit it."""
    life = str(lifecycle_id or getattr(trader, "_hold_trail_active_id", "") or "").strip()
    if not life:
        pos = getattr(trader, "_position", None)
        life = str(getattr(pos, "position_lifecycle_id", "") or "").strip() if pos is not None else ""
    if life:
        _emit_stage(trader, lifecycle_id=life, stage="isolated", exit_reason=reason)
        book = _book(trader)
        if life in book:
            book[life]["closed"] = True
    if not lifecycle_id or str(getattr(trader, "_hold_trail_active_id", "") or "") == life:
        trader._hold_trail_active_id = ""
