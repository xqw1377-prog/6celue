"""P4 time contract. Scores do not define these clocks."""
from __future__ import annotations

from typing import Any

from engine.three_early_shadow.p38a_timing import confirmation_lead_minutes

FAMILIES = ("DECAY", "RETEST", "FAILED_RECLAIM", "COMPRESSION")
CHASE_GRACE_MS = 15 * 60 * 1000


def lead_minutes(breakout_ms: int | None, event_ms: int | None) -> float | None:
    return confirmation_lead_minutes(breakout_ms, event_ms)


def lead_status(lead: float | None, *, present: bool, missing_label: str) -> str:
    if not present:
        return missing_label
    if lead is None:
        return "NO_BREAKOUT_TIME"
    if lead > 0:
        return "EARLY_BEFORE_BREAKOUT"
    if lead < 0:
        return "LATE_AFTER_BREAKOUT"
    return "AT_BREAKOUT"


def assemble_clocks(
    events: list[dict[str, Any]],
    *,
    side: str,
    breakout_ms: int | None,
) -> dict[str, Any]:
    directed = [e for e in events if e.get("side") == side]
    directed.sort(key=lambda e: int(e["confirm_ms"]))
    watch = directed[0] if directed else None
    families_seen: dict[str, dict[str, Any]] = {}
    determination = None
    for ev in directed:
        families_seen.setdefault(str(ev["family"]), ev)
        if len(families_seen) >= 2 and determination is None:
            determination = ev
    entry = None
    chase = None
    invalidation = None
    if determination is not None:
        for ev in directed:
            if int(ev["confirm_ms"]) < int(determination["confirm_ms"]):
                continue
            if ev.get("invalidation_level") is None:
                continue
            t = int(ev["confirm_ms"])
            invalidation = float(ev["invalidation_level"])
            if breakout_ms is None or t <= int(breakout_ms) + CHASE_GRACE_MS:
                entry = ev
                break
            chase = ev
            break
    if invalidation is None:
        for ev in reversed(directed):
            if ev.get("invalidation_level") is not None:
                invalidation = float(ev["invalidation_level"])
                break
    watch_ms = int(watch["confirm_ms"]) if watch else None
    det_ms = int(determination["confirm_ms"]) if determination else None
    entry_ms = int(entry["confirm_ms"]) if entry else None
    return {
        "WATCH_TIME": watch_ms,
        "DETERMINATION_TIME": det_ms,
        "ENTRY_TIME": entry_ms,
        "BREAKOUT_TIME": breakout_ms,
        "watch_family": watch["family"] if watch else None,
        "determination_families": sorted(families_seen) if determination else [],
        "invalidation_level": invalidation,
        "entry_is_chase": chase is not None,
        "watch_lead_minutes": lead_minutes(breakout_ms, watch_ms),
        "determination_lead_minutes": lead_minutes(breakout_ms, det_ms),
        "entry_lead_minutes": lead_minutes(breakout_ms, entry_ms),
        "watch_status": lead_status(lead_minutes(breakout_ms, watch_ms), present=watch is not None, missing_label="MISS_NO_WATCH"),
        "determination_status": lead_status(lead_minutes(breakout_ms, det_ms), present=determination is not None, missing_label="MISS_NO_DETERMINATION"),
        "entry_status": (
            "CHASE_NOT_EARLY" if chase is not None
            else lead_status(lead_minutes(breakout_ms, entry_ms), present=entry is not None, missing_label="MISS_NO_ENTRY")
        ),
        "n_events": len(directed),
        "families_present": sorted({str(e["family"]) for e in directed}),
    }
