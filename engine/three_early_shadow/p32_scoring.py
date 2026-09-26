"""P3.2 strength split and propagation evidence decomposition."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from engine.three_early_shadow.p3_diagnostic import Evidence

PERSISTENCE_WEIGHTS = {
    "daily_pressure": 0.20,
    "four_hour_pressure": 0.30,
    "medium_structure": 0.25,
    "behavior": 0.25,
}
ACCELERATION_WEIGHTS = {
    "breadth_propagation": 0.45,
    "core_confirmation": 0.30,
    "participation": 0.25,
}


@dataclass(frozen=True)
class PropagationSplit:
    coverage_hold: bool
    coverage_expanding: bool
    breadth_level: float
    breadth_accel: float
    core_aligned: float
    hold_reason: str
    expanding_reason: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class StrengthAxes:
    persistence_score: float
    acceleration_score: float
    composite_legacy_score: float
    persistence_strength: str
    acceleration_gate_open: bool

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def persistence_score(components: dict[str, float]) -> float:
    return round(
        100.0 * sum(PERSISTENCE_WEIGHTS[k] * components.get(k, 0.0) for k in PERSISTENCE_WEIGHTS),
        6,
    )


def acceleration_score(components: dict[str, float]) -> float:
    return round(
        100.0 * sum(ACCELERATION_WEIGHTS[k] * components.get(k, 0.0) for k in ACCELERATION_WEIGHTS),
        6,
    )


def propagation_split(
    *,
    side: str,
    breadth_level: float,
    breadth_accel: float,
    core_aligned: float,
    hold_threshold: float = 0.55,
) -> PropagationSplit:
    if side == "DOWN":
        hold = breadth_level >= hold_threshold
        expanding = breadth_accel > 0 or core_aligned >= 0.5
    elif side == "UP":
        hold = breadth_level >= hold_threshold
        expanding = breadth_accel > 0 or core_aligned >= 0.5
    else:
        hold = False
        expanding = False
    return PropagationSplit(
        coverage_hold=hold,
        coverage_expanding=expanding,
        breadth_level=round(breadth_level, 6),
        breadth_accel=round(breadth_accel, 6),
        core_aligned=round(core_aligned, 6),
        hold_reason="same_direction_coverage_above_threshold" if hold else "coverage_below_threshold",
        expanding_reason=(
            "breadth_expanding_or_core_confirmed" if expanding else "coverage_not_expanding"
        ),
    )


def persistence_strength(
    score: float,
    *,
    evidence_complete: bool,
    persistence: int,
    params: dict[str, Any],
) -> str:
    if score < 40.0:
        return "WEAK"
    if score < float(params["building_score"]):
        return "WEAK"
    if score < float(params["early_confirmed_score"]):
        return "BUILDING"
    if not evidence_complete or persistence < int(params["evidence_persistence_checkpoints"]):
        return "BUILDING"
    if score >= 85.0:
        return "STRONG"
    if score >= float(params["clear_score"]):
        return "CLEAR"
    return "EARLY_CONFIRMED"


def build_strength_axes(
    *,
    components: dict[str, float],
    evidence_complete: bool,
    persistence: int,
    params: dict[str, Any],
    use_persistence_for_strength: bool,
) -> StrengthAxes:
    p_score = persistence_score(components)
    a_score = acceleration_score(components)
    legacy = round(
        100.0 * sum(
            v * components.get(k, 0.0)
            for k, v in {
                "daily_pressure": 0.15,
                "four_hour_pressure": 0.25,
                "medium_structure": 0.15,
                "breadth_propagation": 0.15,
                "core_confirmation": 0.10,
                "behavior": 0.10,
                "participation": 0.10,
            }.items()
        ),
        6,
    )
    strength_input = p_score if use_persistence_for_strength else legacy
    p_str = persistence_strength(
        strength_input, evidence_complete=evidence_complete, persistence=persistence, params=params,
    )
    gate_open = a_score >= float(params.get("acceleration_gate_score", 22.0))
    return StrengthAxes(
        persistence_score=p_score,
        acceleration_score=a_score,
        composite_legacy_score=legacy,
        persistence_strength=p_str,
        acceleration_gate_open=gate_open,
    )


def split_propagation_evidence(
    *,
    side: str,
    structure_pass: bool,
    structure_value: float,
    propagation: PropagationSplit,
    behavior_pass: bool,
    behavior_value: float,
) -> tuple[Evidence, ...]:
    return (
        Evidence(
            "structure", side, structure_pass, structure_value,
            f"{side}_STRUCTURE_PASS" if structure_pass else f"{side}_STRUCTURE_MISSING",
            "" if structure_pass else "registered_level_holds",
        ),
        Evidence(
            "propagation_hold", side, propagation.coverage_hold, propagation.breadth_level,
            f"{side}_COVERAGE_HOLD_PASS" if propagation.coverage_hold else f"{side}_COVERAGE_HOLD_FAIL",
            "" if propagation.coverage_hold else propagation.hold_reason,
        ),
        Evidence(
            "propagation_expanding", side, propagation.coverage_expanding, propagation.breadth_accel,
            f"{side}_COVERAGE_EXPANDING_PASS" if propagation.coverage_expanding else f"{side}_COVERAGE_EXPANDING_FAIL",
            "" if propagation.coverage_expanding else propagation.expanding_reason,
        ),
        Evidence(
            "behavior", side, behavior_pass, behavior_value,
            f"{side}_BEHAVIOR_PASS" if behavior_pass else f"{side}_BEHAVIOR_MISSING",
            "" if behavior_pass else "no_behavior_confirmation",
        ),
    )


def minimum_evidence_complete(evidence: tuple[Evidence, ...], side: str) -> bool:
    side_ev = [e for e in evidence if e.side == side]
    families = {e.family: e.passed for e in side_ev}
    return bool(
        families.get("structure")
        and families.get("propagation_hold")
        and families.get("behavior")
    )
