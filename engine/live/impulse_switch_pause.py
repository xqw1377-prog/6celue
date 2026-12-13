"""Pause new P0 aligned opens after an observed 4H impulse side switch.

Default off. Enabling it is a separate operating decision. The mark is an
audit field, not entry_mode, so other permission branches stay as they are.
A candidate is in scope only when all of these are true:

- the candidate source is P0_ALIGNED_MR
- the guard is OFF with IMPULSE_4H_REVERSAL
- the allowed side was observed changing into LONG or SHORT
- the candidate side is that new allowed side

No previous snapshot means the switch was not observed, so the candidate is
left alone. A wider "any aligned open" rule is not used.
"""
from __future__ import annotations

import json
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

PAUSE_REASON = "IMPULSE_SWITCH_PAUSE"
_ENV = "V5_P0_IMPULSE_SWITCH_PAUSE"


@dataclass
class _Window:
    side: str
    switch_id: str


_window: _Window | None = None
_shadow_seen: set[str] = set()


def reset_for_tests() -> None:
    global _window
    _window = None
    _shadow_seen.clear()


def pause_enabled() -> bool:
    return str(os.environ.get(_ENV, "0") or "0").strip().lower() in {"1", "true", "yes", "on"}


def allowed_side(snap: Any) -> str:
    if snap is None:
        return ""
    ml = str(getattr(snap, "mr_long_permission", "") or "")
    ms = str(getattr(snap, "mr_short_permission", "") or "")
    blocked = str(getattr(snap, "blocked_side", "") or "")
    if ml == "ALLOW" and blocked not in {"LONG", "BOTH"}:
        if ms == "ALLOW" and blocked not in {"SHORT", "BOTH"}:
            return "BOTH"
        return "LONG"
    if ms == "ALLOW" and blocked not in {"SHORT", "BOTH"}:
        return "SHORT"
    return ""


def note_guard_snapshot(prev: Any, new: Any) -> None:
    """Keep one switch window for the whole observed impulse, not one snapshot.

    The window opens only when the allowed side is seen changing into
    OFF + IMPULSE_4H_REVERSAL. Later snapshots that stay on that side keep
    the same switch id, so a second and third candidate still match.
    The id is dropped when the guard leaves that state. No previous
    snapshot means a switch was not observed, including a process start
    in the middle of a window. Does not change guard permissions.
    """
    global _window
    if new is None:
        return
    new_allow = allowed_side(new)
    state = str(getattr(new, "guard_state", "") or "")
    reason = str(getattr(new, "block_reason", "") or "")
    still = (
        _window is not None
        and state == "OFF"
        and reason.startswith("IMPULSE_4H_REVERSAL")
        and new_allow == _window.side
    )
    if _window is not None and not still:
        _window = None
    if prev is None:
        return
    prev_allow = allowed_side(prev)
    if (
        state == "OFF"
        and reason.startswith("IMPULSE_4H_REVERSAL")
        and new_allow in {"LONG", "SHORT"}
        and new_allow != prev_allow
    ):
        _window = _Window(side=new_allow, switch_id=f"{time.time():.3f}|{new_allow}")


def matching_switch_side(entry_source: str, side: str) -> str:
    if str(entry_source or "") != "P0_ALIGNED_MR":
        return ""
    if _window is None or _window.side != str(side or "").upper():
        return ""
    return _window.side


def active_switch_id() -> str:
    return _window.switch_id if _window is not None else ""


def is_target(entry_source: str, side: str, switch_side: str) -> bool:
    side_u = str(side or "").upper()
    return (
        str(entry_source or "") == "P0_ALIGNED_MR"
        and str(switch_side or "").upper() in {"LONG", "SHORT"}
        and str(switch_side or "").upper() == side_u
    )


def should_pause(entry_source: str, side: str, switch_side: str) -> bool:
    return pause_enabled() and is_target(entry_source, side, switch_side)


def candidate_action(entry_source: str, side: str, switch_side: str) -> str:
    """``pause`` blocks. ``would_pause`` only records. ``""`` is not the class."""
    if not is_target(entry_source, side, switch_side):
        return ""
    return "pause" if pause_enabled() else "would_pause"


def _coin_state(symbol: str) -> str:
    try:
        from engine.orthogonal.directional_guard import _coin_state_for

        coin = str(symbol or "").upper().replace("USDT", "")
        return str(_coin_state_for(coin) or "UNKNOWN")
    except Exception:
        return "UNKNOWN"


def record_pause(
    *,
    signal_id: str,
    symbol: str,
    side: str,
    entry_source: str,
    switch_side: str,
    path: str,
    planned_risk_pct: float | None = None,
    state_dir: Path | str | None = None,
    would_pause: bool = False,
) -> None:
    sid = str(signal_id or "").strip()
    seen_key = f"{'would' if would_pause else 'pause'}|{sid}"
    if not sid or seen_key in _shadow_seen:
        return
    _shadow_seen.add(seen_key)
    row = {
        "ts": time.time(),
        "signal_id": sid,
        "symbol": str(symbol or ""),
        "side": str(side or "").upper(),
        "entry_source": str(entry_source or ""),
        "impulse_switch_side": str(switch_side or "").upper(),
        "impulse_switch_id": active_switch_id(),
        "coin_state": _coin_state(symbol),
        "planned_risk_pct": planned_risk_pct,
        "would_pause": bool(would_pause),
        "reject_reason": "" if would_pause else PAUSE_REASON,
        "path": str(path or ""),
    }
    directory = Path(state_dir) if state_dir else Path("state_live")
    directory.mkdir(parents=True, exist_ok=True)
    with (directory / "impulse_switch_pause_shadow.jsonl").open("a", encoding="utf8") as fh:
        fh.write(json.dumps(row, ensure_ascii=False) + "\n")
