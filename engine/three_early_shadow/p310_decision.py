"""P3.10 pre-registered PROBE-value ruling. No combined UP+DOWN score."""
from __future__ import annotations

from statistics import median
from typing import Any

SIDES = ("UP", "DOWN")


def _side_rows(rows: list[dict[str, Any]], side: str) -> list[dict[str, Any]]:
    return [r for r in rows if r.get("side") == side]


def coverage_and_lead(rows: list[dict[str, Any]]) -> dict[str, Any]:
    n = len(rows)
    probes = [r for r in rows if r.get("has_probe")]
    misses = [r for r in rows if r.get("probe_miss")]
    leads = [r["probe_lead_minutes"] for r in probes if r.get("probe_lead_minutes") is not None]
    statuses: dict[str, int] = {}
    for r in rows:
        k = str(r.get("lead_status") or "UNKNOWN")
        statuses[k] = statuses.get(k, 0) + 1
    return {
        "n_macros": n,
        "n_with_probe": len(probes),
        "n_miss_no_probe": len(misses),
        "probe_rate": (len(probes) / n) if n else None,
        "miss_rate": (len(misses) / n) if n else None,
        "median_probe_lead_minutes_among_present": float(median(leads)) if leads else None,
        "n_with_lead": len(leads),
        "lead_status_counts": statuses,
        "median_lead_excludes_misses": True,
        "misses_not_silently_dropped": True,
    }


def path_rates(rows: list[dict[str, Any]]) -> dict[str, Any]:
    probes = [r for r in rows if r.get("has_probe")]
    labels: dict[str, int] = {}
    for r in probes:
        lab = str((r.get("path") or {}).get("first_event") or "NOT_EVALUATED")
        labels[lab] = labels.get(lab, 0) + 1
    evaluated = [
        r for r in probes
        if str((r.get("path") or {}).get("first_event")) in {
            "VALID_SPACE_BEFORE_INVALIDATION", "INVALIDATION_BEFORE_VALID_SPACE",
        }
    ]
    valid = sum(1 for r in evaluated if r["path"]["first_event"] == "VALID_SPACE_BEFORE_INVALIDATION")
    fail = sum(1 for r in evaluated if r["path"]["first_event"] == "INVALIDATION_BEFORE_VALID_SPACE")
    n_ev = len(evaluated)
    return {
        "n_probes": len(probes),
        "first_event_counts": labels,
        "n_evaluated_paths": n_ev,
        "valid_space_before_invalidation_rate": (valid / n_ev) if n_ev else None,
        "invalidation_first_rate": (fail / n_ev) if n_ev else None,
    }


def confirmation_by_path(rows: list[dict[str, Any]]) -> dict[str, Any]:
    def _rate(subset: list[dict[str, Any]]) -> float | None:
        if not subset:
            return None
        return sum(1 for r in subset if (r.get("confirmation_after_probe") or {}).get("arrived")) / len(subset)

    probes = [r for r in rows if r.get("has_probe")]
    valid = [r for r in probes if (r.get("path") or {}).get("first_event") == "VALID_SPACE_BEFORE_INVALIDATION"]
    fail = [r for r in probes if (r.get("path") or {}).get("first_event") == "INVALIDATION_BEFORE_VALID_SPACE"]
    return {
        "confirm_rate_all_probes": _rate(probes),
        "confirm_rate_valid_space": _rate(valid),
        "confirm_rate_invalidation_first": _rate(fail),
        "n_valid_space": len(valid),
        "n_invalidation_first": len(fail),
        "arm_consumed_does_not_void_this": True,
    }


def negative_probe_table(cluster_rows: list[dict[str, Any]]) -> dict[str, Any]:
    by_primary: dict[str, dict[str, int]] = {}
    by_any: dict[str, dict[str, int]] = {}
    for row in cluster_rows:
        primary = str(row.get("label") or "UNKNOWN")
        has = bool(row.get("has_probe"))
        bucket = by_primary.setdefault(primary, {"n_clusters": 0, "n_with_probe": 0})
        bucket["n_clusters"] += 1
        bucket["n_with_probe"] += int(has)
        for lab in row.get("labels") or [primary]:
            b = by_any.setdefault(str(lab), {"n_clusters_containing": 0, "n_with_probe": 0})
            b["n_clusters_containing"] += 1
            b["n_with_probe"] += int(has)
    def _rates(src: dict[str, dict[str, int]], nkey: str) -> dict[str, Any]:
        out = {}
        for lab, b in sorted(src.items()):
            n = b[nkey]
            out[lab] = {
                **b,
                "probe_rate": (b["n_with_probe"] / n) if n else None,
            }
        return out
    return {
        "by_primary_label": _rates(by_primary, "n_clusters"),
        "by_any_label_in_cluster": _rates(by_any, "n_clusters_containing"),
        "not_false_confirmation_rate": True,
    }


def decide(
    *,
    val_by_side: dict[str, dict[str, Any]],
    train_by_side: dict[str, dict[str, Any]],
    trend_probe_rate: dict[str, float | None],
    negative: dict[str, Any],
    rule: dict[str, Any],
) -> dict[str, Any]:
    min_n = int(rule.get("min_val_n_per_side", 3))
    min_paths = int(rule.get("min_evaluated_paths_per_side", 3))
    slack = 0.25
    blockers: list[str] = []
    notes: list[str] = []
    for side in SIDES:
        cov = val_by_side[side]["coverage"]
        path = val_by_side[side]["path"]
        train_cov = train_by_side[side]["coverage"]
        if int(cov["n_macros"]) < min_n:
            blockers.append(f"{side}_val_n_below_{min_n}")
        if cov["median_probe_lead_minutes_among_present"] is None:
            blockers.append(f"{side}_val_no_probe_lead")
        elif float(cov["median_probe_lead_minutes_among_present"]) <= 0:
            blockers.append(f"{side}_val_median_lead_not_before_breakout")
        if int(path["n_evaluated_paths"]) < min_paths:
            blockers.append(f"{side}_val_evaluated_paths_below_{min_paths}")
        v = path.get("valid_space_before_invalidation_rate")
        f = path.get("invalidation_first_rate")
        if v is None or f is None:
            blockers.append(f"{side}_val_path_unevaluated")
        elif float(f) > float(v):
            blockers.append(f"{side}_val_invalidation_first_dominates")
        tlead = train_cov.get("median_probe_lead_minutes_among_present")
        if rule.get("train_val_lead_sign_agreement"):
            vlead = cov.get("median_probe_lead_minutes_among_present")
            if tlead is None or vlead is None or (tlead > 0) != (vlead > 0):
                blockers.append(f"{side}_train_val_lead_sign_disagree")
        fb = ((negative.get("by_primary_label") or {}).get("FALSE_BREAK") or {}).get("probe_rate")
        tr = trend_probe_rate.get(side)
        if fb is not None and tr is not None and float(fb) - float(tr) > slack:
            notes.append(f"{side}_false_break_probe_rate_exceeds_trend_plus_{slack}")
            # cost is high but not an automatic veto; recorded for the ruling text
    hard_lack = any(
        "median_lead_not_before_breakout" in b
        or "invalidation_first_dominates" in b
        or "no_probe_lead" in b
        for b in blockers
    )
    thin = any(
        "val_n_below" in b or "evaluated_paths_below" in b or "path_unevaluated" in b
        for b in blockers
    )
    if not blockers:
        ruling = "PROBE_HAS_STABLE_EARLY_VALUE"
        reason = "both sides early vs breakout and valid space not dominated by invalidation; negative probes reported not zero-required"
    elif thin and not hard_lack:
        ruling = "INSUFFICIENT_EVIDENCE"
        reason = "cannot claim value or lack of value: coverage or evaluated paths too thin"
    elif hard_lack:
        ruling = "PROBE_LACKS_VALUE"
        reason = "at least one side is not early vs breakout, has no probes, or invalidation-first dominates"
    else:
        ruling = "INSUFFICIENT_EVIDENCE"
        reason = "benefit/cost not stable across train/val"

    return {
        "ruling": ruling,
        "blockers": blockers,
        "cost_notes": notes,
        "reason": reason,
        "used_combined_up_down_score": False,
        "required_zero_negative_probes": False,
    }
