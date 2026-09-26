"""Classify a no-candidate event after contract + single-door ablations."""
from __future__ import annotations

from typing import Any

TREND_EXPECTED = {
    "TRUE_TREND", "SHARP_DROP", "SLOW_DROP", "SHARP_RALLY", "SLOW_RALLY", "PULLBACK_CONTINUATION",
}
SILENCE_OK = {"CHOP", "UNTRIGGERED", "FALSE_BREAK", "FALSE_BREAKOUT", "BTC_SIPHON"}


def classify_event(
    *,
    scenario: dict[str, Any],
    warmup_complete: bool,
    warmup_notes: tuple[str, ...],
    contract_candidates: int,
    breakout_hits: tuple[str, ...],
    ablation_added: dict[str, int],
    evidence_intersection: int,
    first_blocker: str | None,
    first_funnel_fail: str | None = None,
) -> dict[str, Any]:
    labeled_side = scenario.get("side")
    matching_break = any(
        hit.startswith(str(labeled_side)) for hit in breakout_hits
    ) if labeled_side in {"UP", "DOWN"} else bool(breakout_hits)

    if contract_candidates > 0:
        return {
            "class": "REACHABLE",
            "detail": f"contract emitted {contract_candidates} BTC direction candidate(s)",
            "primary_door": None,
        }
    if not warmup_complete:
        return {
            "class": "DATA_INSUFFICIENT",
            "detail": ",".join(warmup_notes) or "warmup incomplete",
            "primary_door": "warmup_window",
        }
    time_added = int(ablation_added.get("RELAX_TIME_ALIGN", 0) or 0)
    if time_added > 0:
        return {
            "class": "DATA_INSUFFICIENT",
            "detail": f"RELAX_TIME_ALIGN added {time_added} in-window candidate(s); extra history, not a threshold",
            "primary_door": "warmup_window",
        }
    added = {
        k: v for k, v in ablation_added.items()
        if k not in {"CONTRACT", "RELAX_TIME_ALIGN"} and v > 0
    }
    if scenario.get("type") in SILENCE_OK:
        extra = ""
        if added:
            door = max(added, key=lambda k: added[k])
            extra = f"; relaxing {door} would add {added[door]} candidate(s)"
        return {
            "class": "CORRECT_SILENCE",
            "detail": "labeled non-trade or false-break window stayed silent under contract" + extra,
            "primary_door": first_funnel_fail or first_blocker,
        }
    if scenario.get("type") in TREND_EXPECTED and labeled_side in {"UP", "DOWN"} and not matching_break:
        return {
            "class": "LABEL_INVALID",
            "detail": "labeled directional event had no matching operational_breakout in-window",
            "primary_door": None,
        }
    if added:
        door = max(added, key=lambda k: added[k])
        return {
            "class": "RULE_TOO_STRICT",
            "detail": f"single-door ablation {door} added {added[door]} labeled-side candidate(s)",
            "primary_door": door,
        }
    if first_funnel_fail == "ARM_GATE":
        return {
            "class": "IMPLEMENTATION_UNREACHABLE",
            "detail": "EARLY_CONFIRMED and evidence intersection occurred but Arm never ARMED",
            "primary_door": "arm",
        }
    if evidence_intersection == 0 or first_funnel_fail in {
        "BUILD_GATE", "EVIDENCE_INTERSECTION", "EARLY_CONFIRMED_GATE",
    }:
        return {
            "class": "RULE_TOO_STRICT",
            "detail": (
                f"first funnel fail={first_funnel_fail}; "
                "single-door ablations still silent"
            ),
            "primary_door": first_funnel_fail or first_blocker,
        }
    return {
        "class": "CORRECT_SILENCE",
        "detail": "warmup ok, no reachable candidate under single-door relaxations",
        "primary_door": first_funnel_fail or first_blocker,
    }
