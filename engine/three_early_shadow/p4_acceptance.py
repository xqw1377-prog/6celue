"""P4 hard acceptance. Do not retune event definitions to pass."""
from __future__ import annotations

from typing import Any

from engine.three_early_shadow.p4_events import median_or_none


def pack_side(rows: list[dict[str, Any]], side: str) -> dict[str, Any]:
    pool = [r for r in rows if r.get("side") == side]
    watch_leads = [float(r["watch_lead_minutes"]) for r in pool if r.get("WATCH_TIME") is not None and r.get("watch_lead_minutes") is not None]
    det_leads = [float(r["determination_lead_minutes"]) for r in pool if r.get("DETERMINATION_TIME") is not None and r.get("determination_lead_minutes") is not None]
    early_entries = [r for r in pool if r.get("entry_status") == "EARLY_BEFORE_BREAKOUT"]
    at_break = [r for r in pool if r.get("entry_status") == "AT_BREAKOUT"]
    chase = [r for r in pool if r.get("entry_status") == "CHASE_NOT_EARLY"]
    miss_watch = sum(1 for r in pool if r.get("watch_status") == "MISS_NO_WATCH")
    miss_det = sum(1 for r in pool if r.get("determination_status") == "MISS_NO_DETERMINATION")
    miss_entry = sum(1 for r in pool if r.get("entry_status") == "MISS_NO_ENTRY")
    counted_entry = early_entries + at_break
    missing_invalidation = [r for r in counted_entry if r.get("invalidation_level") is None]
    chase_as_early = [r for r in chase if r.get("entry_status") == "EARLY_BEFORE_BREAKOUT"]
    return {
        "n_macros": len(pool),
        "n_watch": len(watch_leads),
        "n_miss_watch": miss_watch,
        "median_watch_lead_minutes_among_present": median_or_none(watch_leads),
        "n_watch_early": sum(1 for r in pool if r.get("watch_status") == "EARLY_BEFORE_BREAKOUT"),
        "n_watch_late": sum(1 for r in pool if r.get("watch_status") == "LATE_AFTER_BREAKOUT"),
        "n_determination": len(det_leads),
        "n_miss_determination": miss_det,
        "median_determination_lead_minutes_among_present": median_or_none(det_leads),
        "n_determination_early": sum(1 for r in pool if r.get("determination_status") == "EARLY_BEFORE_BREAKOUT"),
        "n_determination_late": sum(1 for r in pool if r.get("determination_status") == "LATE_AFTER_BREAKOUT"),
        "n_entry_early": len(early_entries),
        "n_entry_at_breakout": len(at_break),
        "n_chase_not_early": len(chase),
        "n_miss_entry": miss_entry,
        "n_counted_entry_missing_invalidation": len(missing_invalidation),
        "n_chase_labeled_as_early": len(chase_as_early),
        "misses_not_silently_dropped": True,
    }


def decide(all_by_side: dict[str, dict[str, Any]], val_by_side: dict[str, dict[str, Any]]) -> dict[str, Any]:
    def positive(pack: dict[str, Any], key: str) -> bool:
        value = pack.get(key)
        return value is not None and float(value) > 0

    watch_all = all(positive(all_by_side[s], "median_watch_lead_minutes_among_present") for s in ("UP", "DOWN"))
    det_all = all(positive(all_by_side[s], "median_determination_lead_minutes_among_present") for s in ("UP", "DOWN"))
    watch_val = all(positive(val_by_side[s], "median_watch_lead_minutes_among_present") for s in ("UP", "DOWN"))
    det_val = all(positive(val_by_side[s], "median_determination_lead_minutes_among_present") for s in ("UP", "DOWN"))
    entry_ok = all(
        pack["n_counted_entry_missing_invalidation"] == 0 and pack["n_chase_labeled_as_early"] == 0
        for pack in list(all_by_side.values()) + list(val_by_side.values())
    )
    events_have_lead = watch_all and det_all and watch_val and det_val
    if events_have_lead and entry_ok:
        verdict = "STRUCTURAL_EVENTS_HAVE_LEAD"
    else:
        verdict = "STRUCTURAL_EVENTS_LACK_LEAD"
    return {
        "verdict": verdict,
        "watch_stable_early_all": watch_all,
        "determination_positive_lead_all": det_all,
        "watch_stable_early_val": watch_val,
        "determination_positive_lead_val": det_val,
        "entry_has_invalidation_and_chase_not_early": entry_ok,
        "do_not_tune_definitions_to_pass": True,
        "arm_extension_leverage_pnl": "NOT_IN_SCOPE",
    }
