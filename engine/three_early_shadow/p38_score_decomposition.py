"""P3.8 score decomposition for V2/V3 — no re-tuning on validation fold."""
from __future__ import annotations

import math
from typing import Any

from engine.three_early_shadow.p37_selection import P37_VERSIONS

WEIGHTS = {
    "direction_recognition": 0.35,
    "funnel_early_confirmed": 0.25,
    "lead_bonus": 0.20,
    "miss_at_breakout_penalty": -0.15,
    "confirmed_after_move_penalty": -0.25,
}


def wilson_ci(successes: int, n: int, z: float = 1.96) -> tuple[float | None, float | None]:
    if n <= 0:
        return None, None
    p = successes / n
    denom = 1 + z * z / n
    centre = p + z * z / (2 * n)
    margin = z * math.sqrt((p * (1 - p) + z * z / (4 * n)) / n)
    lo = (centre - margin) / denom
    hi = (centre + margin) / denom
    return round(lo, 4), round(hi, 4)


def _side_components(rows: list[dict[str, Any]], side: str) -> dict[str, Any]:
    pool = [r for r in rows if r.get("side") == side]
    n = len(pool)
    if n == 0:
        return {"n": 0}
    rec_n = sum(1 for r in pool if r.get("direction_recognized"))
    early_n = sum(1 for r in pool if r.get("funnel", {}).get("early_confirmed"))
    miss_n = sum(1 for r in pool if r.get("miss_at_breakout"))
    late_n = sum(1 for r in pool if r.get("confirmed_after_move"))
    leads = [r["early_confirmed_lead_minutes"] for r in pool if r.get("early_confirmed_lead_minutes") is not None]
    flip = [r.get("flip_count", 0) for r in pool]
    rec = rec_n / n
    funnel = early_n / n
    miss = miss_n / n
    late = late_n / n
    lead_bonus = 0.0
    if leads:
        med_lead = sorted(leads)[len(leads) // 2]
        lead_bonus = min(max(med_lead, -60.0), 60.0) / 60.0
    contrib = {
        "direction_recognition": rec * WEIGHTS["direction_recognition"],
        "funnel_early_confirmed": funnel * WEIGHTS["funnel_early_confirmed"],
        "lead_bonus": lead_bonus * WEIGHTS["lead_bonus"],
        "miss_at_breakout_penalty": miss * WEIGHTS["miss_at_breakout_penalty"],
        "confirmed_after_move_penalty": late * WEIGHTS["confirmed_after_move_penalty"],
    }
    total = sum(contrib.values())
    return {
        "n": n,
        "direction_recognition_rate": rec,
        "direction_recognition_ci": wilson_ci(rec_n, n),
        "funnel_early_confirmed_rate": funnel,
        "funnel_early_confirmed_ci": wilson_ci(early_n, n),
        "miss_at_breakout_rate": miss,
        "miss_at_breakout_ci": wilson_ci(miss_n, n),
        "confirmed_after_move_rate": late,
        "confirmed_after_move_ci": wilson_ci(late_n, n),
        "median_early_confirmed_lead_minutes": sorted(leads)[len(leads) // 2] if leads else None,
        "median_flip_count": sorted(flip)[len(flip) // 2] if flip else None,
        "score_contributions": contrib,
        "score_total_side": total,
    }


def decompose_version_scores(
    per_macro_rows: list[dict[str, Any]],
    version_id: str,
) -> dict[str, Any]:
    up = _side_components(per_macro_rows, "UP")
    down = _side_components(per_macro_rows, "DOWN")
    total = 0.0
    parts = 0
    for block in (up, down):
        if block.get("n", 0) > 0:
            total += float(block.get("score_total_side", 0.0))
            parts += 1
    return {
        "version": version_id,
        "aggregate_score": total / parts if parts else None,
        "weights": WEIGHTS,
        "by_side": {"UP": up, "DOWN": down},
    }


def compare_v2_v3(
    rows_v2: list[dict[str, Any]],
    rows_v3: list[dict[str, Any]],
    *,
    raw_scores: dict[str, float] | None = None,
) -> dict[str, Any]:
    d2 = decompose_version_scores(rows_v2, "V2")
    d3 = decompose_version_scores(rows_v3, "V3")
    raw_delta = None
    rounded_delta = None
    if raw_scores:
        raw_delta = float(raw_scores.get("V2", 0)) - float(raw_scores.get("V3", 0))
        rounded_delta = round(raw_delta, 3)
    return {
        "V2": d2,
        "V3": d3,
        "raw_delta_V2_minus_V3": raw_delta,
        "rounded_delta_3dp": rounded_delta,
        "comparison_note": "descriptive_only_validation_fold_already_consumed",
    }
