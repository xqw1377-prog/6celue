"""P3.7 preregistered strength/persistence selection — no Arm/Extension claims."""
from __future__ import annotations

from typing import Any

P37_VERSIONS = ("V0", "V1", "V2", "V3")

# Frozen comparator — do not flip equality direction post hoc.
SELECTION_MARGIN = 0.050
DECIMAL_PRECISION = 3
FLOATING_TOLERANCE = 1e-9
COMPARISON_OPERATOR = "rounded_delta_gt_margin"


def margin_passes(raw_delta: float) -> bool:
    rounded = round(float(raw_delta), DECIMAL_PRECISION)
    return rounded > SELECTION_MARGIN


def _score_version(metrics: dict[str, Any], *, penalize_late: bool = True) -> float:
    side_scores = []
    for side in ("UP", "DOWN"):
        s = metrics["by_side"].get(side) or {}
        rec = s.get("direction_recognition_rate") or 0.0
        lead = s.get("median_early_confirmed_lead_minutes")
        miss = s.get("miss_at_breakout_rate") or 1.0
        late = s.get("confirmed_after_move_rate") or 1.0
        funnel = s.get("funnel_early_confirmed_rate") or 0.0
        lead_bonus = 0.0 if lead is None else min(max(lead, -60.0), 60.0) / 60.0
        late_pen = late if penalize_late else 0.0
        side_scores.append(rec * 0.35 + funnel * 0.25 + lead_bonus * 0.20 - miss * 0.15 - late_pen * 0.25)
    return sum(side_scores) / max(len(side_scores), 1)


def select_strength_model(
    val_metrics: dict[str, dict[str, Any]],
    rule: dict[str, Any],
) -> dict[str, Any]:
    scores = {v: _score_version(val_metrics[v], penalize_late=True) for v in P37_VERSIONS}
    ranked = sorted(scores.items(), key=lambda x: x[1], reverse=True)
    best, best_score = ranked[0]
    second_score = ranked[1][1] if len(ranked) > 1 else -999.0
    raw_delta = best_score - second_score
    if not margin_passes(raw_delta):
        return {
            "decision": "CONTINUE_RESEARCH",
            "selected": None,
            "scores": scores,
            "raw_delta": raw_delta,
            "rounded_delta": round(raw_delta, DECIMAL_PRECISION),
            "selection_margin": SELECTION_MARGIN,
            "comparison_operator": COMPARISON_OPERATOR,
            "reason": f"rounded_delta {round(raw_delta, DECIMAL_PRECISION)} not > {SELECTION_MARGIN}",
            "rule_id": rule["strength_rule_id"],
        }
    if scores[best] < float(rule.get("min_val_score", 0.15)):
        return {
            "decision": "CONTINUE_RESEARCH",
            "selected": None,
            "scores": scores,
            "reason": "validation score below floor",
            "rule_id": rule["strength_rule_id"],
        }
    return {
        "decision": "SELECTED",
        "selected": best,
        "scores": scores,
        "reason": f"{best} wins validation with score {best_score:.3f}",
        "rule_id": rule["strength_rule_id"],
    }


def select_persistence_model(
    val_metrics: dict[str, dict[str, Any]],
    strength_selected: str | None,
    rule: dict[str, Any],
) -> dict[str, Any]:
    if not strength_selected:
        return {
            "decision": "CONTINUE_RESEARCH",
            "selected": None,
            "reason": "strength model not selected",
            "rule_id": rule["persistence_rule_id"],
        }
    persist_candidates = [v for v in ("V2", "V3") if v in val_metrics]
    if strength_selected in persist_candidates:
        persist_candidates = [strength_selected] + [v for v in persist_candidates if v != strength_selected]
    scores = {
        v: _score_version(val_metrics[v], penalize_late=True)
        for v in persist_candidates
    }
    if not scores:
        return {
            "decision": "CONTINUE_RESEARCH",
            "selected": None,
            "reason": "no persistence candidates",
            "rule_id": rule["persistence_rule_id"],
        }
    best = max(scores, key=scores.get)
    if scores[best] < float(rule.get("min_persistence_val_score", 0.10)):
        return {
            "decision": "CONTINUE_RESEARCH",
            "selected": None,
            "scores": scores,
            "reason": "persistence validation below floor",
            "rule_id": rule["persistence_rule_id"],
        }
    return {
        "decision": "SELECTED",
        "selected": best,
        "scores": scores,
        "reason": f"{best} persistence axis selected on validation",
        "rule_id": rule["persistence_rule_id"],
    }
