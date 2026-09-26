"""P0 restart-acceptance metrics. Defense clocks, not lead-vs-breakout."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from engine.orthogonal.directional_guard import (
    GUARD_DOWN,
    GUARD_LOCK,
    GUARD_OFF,
    GUARD_STALE,
    GUARD_UP,
    DirectionalGuardManager,
    GuardEvidence,
    check_open,
)


@dataclass
class ReplaySignal:
    ts_ms: int
    side: str
    engine: str = "MR"
    harmful: bool = False
    in_range: bool = False
    pnl_if_filled: float = 0.0
    entry_mode: str = ""
    is_add: bool = False


@dataclass
class ReplayMetrics:
    guard_before_harmful_entry_minutes: float | None = None
    blocked_counter_mr_count: int = 0
    blocked_signal_counterfactual_pnl: float = 0.0
    false_block_duration_in_range: float | None = None
    direction_flip_delay: float | None = None
    stale_fail_closed_count: int = 0
    first_guard_on_ms: int | None = None
    first_harmful_ms: int | None = None
    first_counter_ms: int | None = None
    first_lock_ms: int | None = None
    extra: dict[str, Any] = field(default_factory=dict)


def score_replay(
    windows: list[tuple[int, GuardEvidence]],
    signals: list[ReplaySignal],
    *,
    range_start_ms: int | None = None,
    range_end_ms: int | None = None,
) -> ReplayMetrics:
    mgr = DirectionalGuardManager.get()
    DirectionalGuardManager.reset()
    mgr = DirectionalGuardManager.get()
    snaps: list[tuple[int, Any]] = []
    for ts, ev in windows:
        snaps.append((int(ts), mgr.note_window(ev)))

    first_on = next((ts for ts, s in snaps if s.guard_state in {GUARD_UP, GUARD_DOWN}), None)
    first_lock = next((ts for ts, s in snaps if s.guard_state == GUARD_LOCK), None)
    first_counter = None
    for ts, ev in windows:
        held = ""
        # approximate: after first ON, any later window with reverse facts
        if first_on is not None and ts >= first_on:
            from engine.orthogonal.directional_guard import fast_counter_reason
            held = "DOWN" if any(
                s.guard_state == GUARD_DOWN for t2, s in snaps if t2 <= ts
            ) and not any(s.guard_state == GUARD_UP for t2, s in snaps if t2 <= ts) else ""
            # prefer last directional before this ts
            prior = [s for t2, s in snaps if t2 <= ts]
            held = ""
            for s in reversed(prior):
                if s.guard_state == GUARD_DOWN:
                    held = "DOWN"
                    break
                if s.guard_state == GUARD_UP:
                    held = "UP"
                    break
            if held and fast_counter_reason(ev, held, median_min=0.004):
                first_counter = int(ts)
                break

    first_harmful = min((s.ts_ms for s in signals if s.harmful), default=None)
    lead_min = None
    if first_on is not None and first_harmful is not None:
        lead_min = (int(first_harmful) - int(first_on)) / 60_000.0

    blocked_n = 0
    cf_pnl = 0.0
    stale_n = 0
    for sig in signals:
        prior = [s for ts, s in snaps if ts <= sig.ts_ms]
        snap = prior[-1] if prior else DirectionalGuardManager.get().snapshot()
        DirectionalGuardManager.get().replace_snapshot(snap)
        ok, why = check_open(
            side=sig.side,
            engine_source=sig.engine,
            entry_mode=sig.entry_mode,
            is_add=sig.is_add,
        )
        if (not ok) and "Stale" in why:
            stale_n += 1
        if sig.harmful and not ok:
            blocked_n += 1
            cf_pnl += float(sig.pnl_if_filled or 0.0)

    false_dur = None
    if range_start_ms is not None and range_end_ms is not None:
        blocked_ms = 0
        for i, (ts, snap) in enumerate(snaps):
            nxt = snaps[i + 1][0] if i + 1 < len(snaps) else range_end_ms
            if snap.guard_state in {GUARD_UP, GUARD_DOWN, GUARD_LOCK, GUARD_STALE}:
                lo = max(int(ts), int(range_start_ms))
                hi = min(int(nxt), int(range_end_ms))
                if hi > lo:
                    blocked_ms += hi - lo
        false_dur = blocked_ms / 60_000.0

    flip_delay = None
    if first_counter is not None and first_lock is not None:
        flip_delay = (int(first_lock) - int(first_counter)) / 60_000.0

    return ReplayMetrics(
        guard_before_harmful_entry_minutes=lead_min,
        blocked_counter_mr_count=blocked_n,
        blocked_signal_counterfactual_pnl=round(cf_pnl, 6),
        false_block_duration_in_range=false_dur,
        direction_flip_delay=flip_delay,
        stale_fail_closed_count=stale_n,
        first_guard_on_ms=first_on,
        first_harmful_ms=first_harmful,
        first_counter_ms=first_counter,
        first_lock_ms=first_lock,
        extra={"n_windows": len(snaps), "n_signals": len(signals), "final": snaps[-1][1].guard_state if snaps else GUARD_STALE},
    )
