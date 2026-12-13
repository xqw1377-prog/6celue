"""Record when an aligned hold skips dynamic trailing. Does not change the stop."""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any


def _guard_view() -> dict[str, str]:
    try:
        from engine.orthogonal.directional_guard import last_directional_guard

        snap = last_directional_guard()
    except Exception:
        snap = None
    if snap is None:
        return {"guard_state": "", "guard_version": "", "block_reason": "", "mr_lean": ""}
    return {
        "guard_state": str(getattr(snap, "guard_state", "") or ""),
        "guard_version": str(getattr(snap, "p0_version", "") or ""),
        "block_reason": str(getattr(snap, "block_reason", "") or ""),
        "mr_lean": str(getattr(snap, "mr_lean", "") or ""),
    }


def _bias() -> str:
    try:
        from engine.orthogonal.directional_guard import live_open_bias_side

        return str(live_open_bias_side() or "")
    except Exception:
        return ""


def _append(state_dir: Any, row: dict[str, Any]) -> None:
    if not state_dir:
        return
    path = Path(state_dir) / "aligned_hold_trail_skip.jsonl"
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as fh:
            fh.write(json.dumps(row, ensure_ascii=False) + "\n")
    except Exception:
        return


def note_dynamic_trail_skip(trader: Any, *, reason: str, mark_price: float = 0.0) -> None:
    """One row when hold_with_trend skips a trail update. Throttled by stop and guard."""
    pos = getattr(trader, "_position", None)
    if pos is None:
        return
    side = getattr(pos, "side", "")
    side_s = str(getattr(side, "value", side) or "")
    entry = float(getattr(pos, "entry_price", 0.0) or 0.0)
    stop = float(getattr(pos, "stop_loss", 0.0) or 0.0)
    dist = float(getattr(pos, "risk_distance", 0.0) or 0.0)
    best_r = float(getattr(pos, "best_r", 0.0) or 0.0)
    mark = float(mark_price or 0.0)
    mark_r = 0.0
    if entry > 0 and dist > 1e-12 and mark > 0:
        mark_r = (mark - entry) / dist if side_s == "LONG" else (entry - mark) / dist
    guard = _guard_view()
    row = {
        "kind": "skip",
        "ts": time.time(),
        "coin": str(getattr(trader, "coin", "") or ""),
        "side": side_s,
        "reason": str(reason or ""),
        "entry": entry,
        "stop": stop,
        "best_r": best_r,
        "mark": mark,
        "mark_r": mark_r,
        "portfolio_bias": _bias(),
        **guard,
    }
    prev = getattr(trader, "_hold_trail_skip_note", None) or {}
    same = (
        str(prev.get("reason") or "") == row["reason"]
        and abs(float(prev.get("stop") or 0.0) - stop) < 1e-12
        and str(prev.get("guard_version") or "") == row["guard_version"]
        and str(prev.get("guard_state") or "") == row["guard_state"]
        and time.time() - float(prev.get("ts") or 0.0) < 60.0
    )
    trader._hold_trail_skip_note = row
    if same:
        return
    _append(getattr(trader, "_state_dir", None), row)


def note_hold_trail_exit(trader: Any, *, exit_reason: str, pnl_r: float) -> None:
    """Join the last skip to the exit. No skip means this hold did not take the exemption."""
    prev = getattr(trader, "_hold_trail_skip_note", None)
    if not isinstance(prev, dict) or not prev:
        return
    row = dict(prev)
    row["kind"] = "exit"
    row["exit_ts"] = time.time()
    row["exit_reason"] = str(exit_reason or "")
    row["pnl_r"] = float(pnl_r or 0.0)
    _append(getattr(trader, "_state_dir", None), row)
    trader._hold_trail_skip_note = None
