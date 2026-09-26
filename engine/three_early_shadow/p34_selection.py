"""P3.4 pre-registered Arm and Extension selection rules."""
from __future__ import annotations

from typing import Any


def apply_arm_selection(per_exp: dict, rule: dict) -> dict[str, Any]:
    eligible = rule["eligible"]
    sides = ("UP", "DOWN")
    nets = {}
    misses = {}
    for exp in eligible:
        nets[exp] = {side: per_exp[exp]["by_side"][side]["median_net"] for side in sides}
        misses[exp] = {side: per_exp[exp]["by_side"][side]["missed_trends"] for side in sides}
    a, b = eligible[0], eligible[1]
    better = []
    for side in sides:
        na, nb = nets[a][side], nets[b][side]
        if na is None and nb is None:
            better.append("tie_unevaluated")
        elif na is None:
            better.append(b)
        elif nb is None:
            better.append(a)
        elif abs(na - nb) < 0.15:
            better.append("tie")
        elif na > nb:
            better.append(a)
        else:
            better.append(b)
    decision = "CONTINUE_RESEARCH"
    winner = None
    reason = "default_continue"
    if better[0] == better[1] and better[0] in eligible:
        winner = better[0]
        decision = "SELECT"
        reason = f"{winner} better on both sides"
    if better.count("tie") == 2 or set(better) <= {"tie", "tie_unevaluated"}:
        decision = "CONTINUE_RESEARCH"
        winner = None
        reason = "ARM_ONLY vs COMBINED nets within 0.15pp or a side is unevaluated"
    if better[0] != better[1] and "tie" not in better and "tie_unevaluated" not in better:
        decision = "CONTINUE_RESEARCH"
        winner = None
        reason = f"split by side: UP={better[0]} DOWN={better[1]}"
    return {
        "decision": decision,
        "winner": winner,
        "reason": reason,
        "nets": nets,
        "misses": misses,
        "side_comparison": better,
        "rule_id": rule["id"],
    }


def apply_ext_selection(counts: dict, disagree_2054: bool, rule: dict) -> dict[str, Any]:
    models = rule["models"]

    def _count(bucket: dict, key: str) -> int:
        return int(bucket.get(key, 0))

    nets = {}
    for model in models:
        nets[model] = {}
        for side in ("UP", "DOWN"):
            c = counts[model][side]
            nets[model][side] = (
                _count(c, "TRUE_BLOCK") + _count(c, "CORRECT_ALLOW")
                - _count(c, "FALSE_BLOCK") - _count(c, "MISSED_BLOCK")
            )
    a, b = models
    dominate = all(nets[a][s] - nets[b][s] >= 2 for s in ("UP", "DOWN"))
    dominate_b = all(nets[b][s] - nets[a][s] >= 2 for s in ("UP", "DOWN"))
    if dominate:
        return {
            "decision": "SELECT", "winner": a,
            "reason": f"{a} dominates both sides by >=2",
            "net_scores": nets, "rule_id": rule["id"],
        }
    if dominate_b:
        return {
            "decision": "SELECT", "winner": b,
            "reason": f"{b} dominates both sides by >=2",
            "net_scores": nets, "rule_id": rule["id"],
        }
    reason = (
        "20:54 disagreement and neither dominates both sides"
        if disagree_2054 else "neither model dominates both sides"
    )
    return {
        "decision": "CONTINUE_RESEARCH",
        "winner": None,
        "reason": reason,
        "net_scores": nets,
        "rule_id": rule["id"],
    }
