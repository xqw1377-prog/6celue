"""Coverage gates. Never lower the frozen minima to force a pass."""
from __future__ import annotations

from collections import Counter
from typing import Any

from engine.three_early_shadow.p36_schema import COVERAGE_GATES, CanonicalEvent


def coverage_counts(events: list[CanonicalEvent]) -> dict[str, int]:
    usable = [e for e in events if e.model_usage == "DEV"]
    counts = Counter()
    for ev in usable:
        if ev.event_label == "TREND" and ev.operational_side == "UP":
            counts["TREND_UP"] += 1
        elif ev.event_label == "TREND" and ev.operational_side == "DOWN":
            counts["TREND_DOWN"] += 1
        elif ev.event_label == "FALSE_BREAK":
            counts["FALSE_BREAK"] += 1
        elif ev.event_label in {"CHOP", "UNTRIGGERED"}:
            counts["CHOP_OR_UNTRIGGERED"] += 1
        elif ev.event_label == "SIPHON":
            counts["SIPHON"] += 1
        elif ev.event_label == "PULLBACK_CONTINUATION" and ev.operational_side == "UP":
            counts["PULLBACK_CONTINUATION_UP"] += 1
        elif ev.event_label == "PULLBACK_CONTINUATION" and ev.operational_side == "DOWN":
            counts["PULLBACK_CONTINUATION_DOWN"] += 1
    return dict(counts)


def coverage_status(counts: dict[str, int]) -> dict[str, Any]:
    missing = {k: max(0, need - int(counts.get(k, 0))) for k, need in COVERAGE_GATES.items()}
    ok = all(v == 0 for v in missing.values())
    return {
        "status": "PASS" if ok else "CORPUS_INSUFFICIENT",
        "counts": {k: int(counts.get(k, 0)) for k in COVERAGE_GATES},
        "gates": dict(COVERAGE_GATES),
        "missing": missing,
        "do_not_lower_gates": True,
    }
