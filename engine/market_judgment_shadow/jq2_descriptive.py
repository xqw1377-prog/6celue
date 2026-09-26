"""JQ2B five-level descriptive stats. Not a routing pass."""
from __future__ import annotations

from collections import Counter
from typing import Any, Iterable

from engine.market_judgment_shadow.snapshot import DecisionSnapshot


def describe_five_level(snaps: Iterable[DecisionSnapshot | dict[str, Any]]) -> dict[str, Any]:
    rows: list[dict[str, Any]] = []
    for s in snaps:
        if isinstance(s, DecisionSnapshot):
            rows.append(
                {
                    "as_of_ms": s.as_of_ms,
                    "level": s.committed_level,
                    "state": s.committed_state,
                    "phase": (s.extra or {}).get("phase") or "UNKNOWN",
                }
            )
        else:
            rows.append(
                {
                    "as_of_ms": int(s.get("as_of_ms") or 0),
                    "level": str(s.get("committed_level") or s.get("level") or "L1"),
                    "state": str(s.get("committed_state") or ""),
                    "phase": str((s.get("extra") or {}).get("phase") or s.get("phase") or "UNKNOWN"),
                }
            )
    rows.sort(key=lambda r: r["as_of_ms"])
    levels = [r["level"] for r in rows]
    reach = {lv: levels.count(lv) > 0 for lv in ("L1", "L2", "L3", "L4", "L5")}
    time_in: dict[str, int] = {}
    for i, r in enumerate(rows):
        nxt = rows[i + 1]["as_of_ms"] if i + 1 < len(rows) else r["as_of_ms"]
        time_in[r["level"]] = time_in.get(r["level"], 0) + max(0, nxt - r["as_of_ms"])
    trans = sum(1 for i in range(1, len(rows)) if rows[i]["state"] != rows[i - 1]["state"])
    first_l5 = next((r for r in rows if r["level"] == "L5"), None)
    first_phase = str(first_l5["phase"]) if first_l5 else None
    l5_first_dist = {first_phase: 1} if first_phase else {}
    return {
        "level_reachability": reach,
        "time_in_level_ms": time_in,
        "transition_count": trans,
        "phase_distribution": dict(Counter(r["phase"] for r in rows)),
        "L5_first_seen_phase": first_phase,
        "L5_first_seen_phase_counts": l5_first_dist,
        "L5_describes_trend_not_entry": True,
        "grants_trend_routing": False,
        "grants_entry_permission": False,
    }
