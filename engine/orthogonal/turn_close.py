"""Close lots that stay against a turned portfolio bias.

Opens follow the bias on the first bar. Closes wait until that same side
has held for V5_TURN_CLOSE_HOLD_S (default 30 minutes). Underwater adverse
lots are closed. Profitable ones move the stop to entry, then close if the
bias is still against them after another hold window.

Does not flatten the book, does not grant TREND, and does not read the
unused MR hemostasis flag.
"""
from __future__ import annotations

import time
from dataclasses import dataclass

from engine.orthogonal.constants import env_int

HOLD_S_DEFAULT = 1800


@dataclass
class TurnCloseClock:
    side: str = ""
    since: float = 0.0


_CLOCK = TurnCloseClock()


def hold_seconds() -> int:
    raw = env_int("V5_TURN_CLOSE_HOLD_S", HOLD_S_DEFAULT)
    return raw if raw >= 1 else HOLD_S_DEFAULT


def reset_clock() -> None:
    _CLOCK.side = ""
    _CLOCK.since = 0.0


def bias_held(clock: TurnCloseClock, bias_side: str, now: float, hold_s: int) -> bool:
    side = str(bias_side or "").upper()
    if side not in {"UP", "DOWN"}:
        clock.side = ""
        clock.since = 0.0
        return False
    if clock.side != side or clock.since <= 0:
        clock.side = side
        clock.since = float(now)
        return False
    return (float(now) - float(clock.since)) >= float(hold_s)


def position_action(
    *,
    armed: bool,
    bias_side: str,
    pos_side: str,
    current_r: float,
    be_since: float,
    now: float,
    hold_s: int,
) -> tuple[str, float]:
    """none | tighten_be | full_close, plus the break-even latch timestamp."""
    if not armed:
        return "none", 0.0
    bias = str(bias_side or "").upper()
    side = str(pos_side or "").upper()
    adverse = (bias == "UP" and side == "SHORT") or (bias == "DOWN" and side == "LONG")
    if not adverse:
        return "none", 0.0
    if float(current_r) <= 0.0:
        return "full_close", float(be_since or 0.0)
    since = float(be_since or 0.0)
    if since <= 0.0:
        return "tighten_be", float(now)
    if float(now) - since >= float(hold_s):
        return "full_close", since
    return "none", since


def _bar_now(bar: object) -> float:
    raw = getattr(bar, "timestamp", 0)
    try:
        ts = float(raw)
    except (TypeError, ValueError):
        return time.time()
    if ts > 1e12:
        ts /= 1000.0
    if ts > 1e9:
        return ts
    return time.time()


def apply_turn_close(trader: object, pos: object, bar: object, current_r: float, hold_bars: int, events: list) -> str:
    from engine.orthogonal.directional_guard import live_open_bias_side
    from engine.trader import EventType

    now = _bar_now(bar)
    hold_s = hold_seconds()
    bias = live_open_bias_side()
    armed = bias_held(_CLOCK, bias, now, hold_s)
    side = str(getattr(getattr(pos, "side", ""), "value", getattr(pos, "side", "")) or "")
    action, be_since = position_action(
        armed=armed,
        bias_side=bias,
        pos_side=side,
        current_r=float(current_r or 0.0),
        be_since=float(getattr(pos, "turn_be_since", 0.0) or 0.0),
        now=now,
        hold_s=hold_s,
    )
    pos.turn_be_since = be_since
    if action == "tighten_be":
        trader._maybe_tighten_stop(pos, float(pos.entry_price))
        return "tightened"
    if action == "full_close":
        ep = float(pos.entry_price or 0.0)
        sd = float(getattr(pos, "risk_distance", 0.0) or 0.0)
        pr = float(current_r)
        if sd > 0:
            pr = float(current_r) - (ep * float(getattr(pos, "cost_per_side", 0.0) or 0.0) / sd)
        trader._push_close_event(
            events,
            bar,
            EventType.CLOSE_TURN_FOLLOW,
            float(getattr(bar, "close", 0.0) or 0.0),
            pr,
            int(hold_bars or 0),
        )
        return "closed"
    return "none"
