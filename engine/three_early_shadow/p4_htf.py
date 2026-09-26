"""Daily/4H pressure is background only. It cannot trigger P4 entry."""
from __future__ import annotations

from typing import Any

from engine.three_early_shadow.pressure import PressureSnapshot, TimedBar, pressure_snapshot

HTF_LOOKBACK_MS = 20 * 24 * 60 * 60 * 1000


def timed_visible(bars: list[TimedBar], as_of_ms: int, lookback_ms: int = HTF_LOOKBACK_MS) -> list[TimedBar]:
    floor = int(as_of_ms) - lookback_ms
    return [b for b in bars if floor <= int(b.arrival_time_ms) <= int(as_of_ms)]


def htf_background(snapshot: PressureSnapshot, side: str) -> dict[str, Any]:
    daily = snapshot.daily.confirmed
    four = snapshot.four_hour.confirmed
    daily_acc = daily.dominant_side == side and daily.duration_windows >= 2
    h4_acc = four.dominant_side == side and four.duration_windows >= 2
    aligned = daily.dominant_side == side or four.dominant_side == side
    return {
        "daily_dominant": daily.dominant_side,
        "four_hour_dominant": four.dominant_side,
        "daily_accumulating": daily_acc,
        "four_hour_accumulating": h4_acc,
        "aligned_with_htf": aligned,
        "grants_entry_permission": False,
        "cannot_trigger_entry": True,
    }


def snapshot_at(bars: list[TimedBar], as_of_ms: int | None) -> dict[str, Any] | None:
    if as_of_ms is None:
        return None
    visible = timed_visible(bars, int(as_of_ms))
    snap = pressure_snapshot(visible, as_of_ms=int(as_of_ms), arrival_assumption_ms=1000)
    assert snap.grants_entry_permission is False
    return snap
