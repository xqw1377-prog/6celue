"""P3.6A coverage: same frozen minima, counted on independent clusters."""
from __future__ import annotations

from typing import Any

from engine.three_early_shadow.p36_schema import COVERAGE_GATES
from engine.three_early_shadow.p36a_independence import independence_report


def independence_coverage_status(report: dict[str, Any]) -> dict[str, Any]:
    counts = dict(report.get("independence_gate_counts") or {})
    missing = {k: max(0, need - int(counts.get(k, 0))) for k, need in COVERAGE_GATES.items()}
    ok = all(v == 0 for v in missing.values())
    return {
        "status": "PASS" if ok else "INDEPENDENCE_GATE_FAIL",
        "counts": {k: int(counts.get(k, 0)) for k in COVERAGE_GATES},
        "gates": dict(COVERAGE_GATES),
        "missing": missing,
        "do_not_lower_gates": True,
        "unit": "independent_event_cluster",
        "raw_event_count": report.get("raw_event_count", 0),
        "independent_cluster_count": report.get("independent_cluster_count", 0),
        "effective_sample_count": report.get("effective_sample_count", 0),
    }
