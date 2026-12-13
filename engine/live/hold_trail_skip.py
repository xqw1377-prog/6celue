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
    return {
        "guard_state": state,
        "guard_program_version": program,
        "guard_decision_version": decision,
        "block_reason": reason,
        "mr_lean": lean,
    }


def _bias() -> str:
    try:
        from engine.orthogonal.directional_guard import live_open_bias_side

        return str(live_open_bias_side() or "")
    except Exception:
        return ""


def _exchange_stop(trader: Any, side: str) -> float:
    coin = str(getattr(trader, "coin", "") or "")
    symbol = coin if coin.endswith("USDT") else (f"{coin}USDT" if coin else "")
    if not symbol or not side:
        return 0.0
    try:
        from engine.live.portfolio_risk_budget import confirmed_stop

        note = confirmed_stop(symbol, side)
    except Exception:
        note = None
    if not isinstance(note, dict):
        return 0.0
    try:
        return float(note.get("trigger") or note.get("stop") or note.get("stop_price") or 0.0)
    except (TypeError, ValueError):
        return 0.0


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
        "exchange_stop": _exchange_stop(trader, side_s),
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
    pnl_r: float = 0.0,
    now: float | None = None,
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
    row["pnl_r"] = float(pnl_r or 0.0)
    row["verified"] = stage == "verified"
    _append(getattr(trader, "_state_dir", None), row)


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
    pnl_r: float = 0.0,
    now: float | None = None,
) -> None:
    """Exchange fill observed. Still separate from verification."""
    _emit_stage(
        trader,
        lifecycle_id=lifecycle_id,
        stage="fill",
        exit_reason=exit_reason,
        pnl_r=pnl_r,
        now=now,
    )


def note_hold_trail_verified(
    trader: Any,
    *,
    lifecycle_id: str,
    exit_reason: str = "",
    pnl_r: float = 0.0,
    now: float | None = None,
) -> None:
    _emit_stage(
        trader,
        lifecycle_id=lifecycle_id,
        stage="verified",
        exit_reason=exit_reason,
        pnl_r=pnl_r,
        now=now,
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
    if not old or old == new:
        return
    book = _book(trader)
    row = book.pop(old, None)
    if isinstance(row, dict):
        row["position_lifecycle_id"] = new
        book[new] = row
    if str(getattr(trader, "_hold_trail_active_id", "") or "") == old:
        trader._hold_trail_active_id = new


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
