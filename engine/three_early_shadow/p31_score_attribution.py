"""P3.1 score decomposition: persistence vs acceleration vs exhaustion.

Does not change P3 weights; only explains how sub-scores and components
contribute to strength changes.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

COMPONENT_WEIGHTS = {
    "daily_pressure": 0.15,
    "four_hour_pressure": 0.25,
    "medium_structure": 0.15,
    "breadth_propagation": 0.15,
    "core_confirmation": 0.10,
    "behavior": 0.10,
    "participation": 0.10,
}

PERSISTENCE_COMPONENTS = frozenset({
    "daily_pressure",
    "four_hour_pressure",
    "medium_structure",
    "behavior",
})
ACCELERATION_COMPONENTS = frozenset({
    "breadth_propagation",
    "core_confirmation",
    "participation",
})


@dataclass(frozen=True)
class ScoreAxes:
    direction_persistence: float
    formation_acceleration: float
    exhaustion_evidence: float
    composite_build_score: float

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class PropagationDecomposition:
    breadth_level: float
    breadth_accel_term: float
    core_term: float
    propagation_raw: float
    propagation_pass_requires_accel: bool
    breadth_accel_negative: bool
    interpretation: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ScoreAttribution:
    as_of_ms: int
    side: str
    axes: ScoreAxes
    propagation: PropagationDecomposition
    component_contributions: dict[str, float]
    evidence_families: dict[str, bool]

    def to_dict(self) -> dict[str, Any]:
        return {
            "as_of_ms": self.as_of_ms,
            "side": self.side,
            "axes": self.axes.to_dict(),
            "propagation": self.propagation.to_dict(),
            "component_contributions": self.component_contributions,
            "evidence_families": self.evidence_families,
        }


@dataclass(frozen=True)
class ScoreDelta:
    from_ms: int
    to_ms: int
    score_from: float
    score_to: float
    delta_total: float
    delta_by_component: dict[str, float]
    delta_persistence_axis: float
    delta_acceleration_axis: float
    strength_from: str
    strength_to: str
    downgrade_drivers: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            **asdict(self),
            "downgrade_drivers": list(self.downgrade_drivers),
        }


def _axis_scores(components: dict[str, float]) -> ScoreAxes:
    persistence = 100.0 * sum(
        COMPONENT_WEIGHTS[k] * components.get(k, 0.0) for k in PERSISTENCE_COMPONENTS
    )
    acceleration = 100.0 * sum(
        COMPONENT_WEIGHTS[k] * components.get(k, 0.0) for k in ACCELERATION_COMPONENTS
    )
    composite = 100.0 * sum(
        COMPONENT_WEIGHTS[k] * components.get(k, 0.0) for k in COMPONENT_WEIGHTS
    )
    # Exhaustion is not a positive score; measure how much acceleration fell while persistence held.
    exhaustion = max(0.0, persistence - acceleration) if persistence > acceleration else 0.0
    return ScoreAxes(
        direction_persistence=round(persistence, 6),
        formation_acceleration=round(acceleration, 6),
        exhaustion_evidence=round(exhaustion, 6),
        composite_build_score=round(composite, 6),
    )


def _contributions(components: dict[str, float]) -> dict[str, float]:
    return {
        key: round(100.0 * COMPONENT_WEIGHTS[key] * components.get(key, 0.0), 6)
        for key in COMPONENT_WEIGHTS
    }


def attribute_score(
    *,
    as_of_ms: int,
    side: str,
    raw: dict[str, Any],
) -> ScoreAttribution:
    components = raw["components_down"] if side == "DOWN" else raw["components_up"]
    axes = _axis_scores(components)
    prop_key = "breadth_propagation"
    prop_val = float(components.get(prop_key, 0.0))
    # Reverse-engineer propagation sub-terms from raw diagnostic intermediates if present.
    breadth_level = float(raw.get("breadth_down", raw.get("breadth_up", 0.0)))
    breadth_accel = float(raw.get("breadth_down_accel", raw.get("breadth_up_accel", 0.0)))
    core = float(raw.get("core_down", raw.get("core_up", 0.0)))
    level_term = 0.65 * breadth_level
    accel_term = 0.20 * max(breadth_accel, 0.0)
    core_term = 0.15 * core
    side_evidence = [e for e in raw["evidence"] if e.side == side]
    prop_ev = next((e for e in side_evidence if e.family == "propagation"), None)
    prop_pass = bool(prop_ev.passed) if prop_ev else False
    accel_neg = breadth_accel <= 0 and breadth_level >= 0.55
    if accel_neg and prop_pass:
        interp = "breadth_level_high_but_accel_term_zero; propagation_pass_via_core_fallback"
    elif accel_neg:
        interp = "breadth_stopped_accelerating; should_affect_new_opportunity_not_auto_invalidate_direction"
    else:
        interp = "acceleration_active_or_level_insufficient"
    propagation = PropagationDecomposition(
        breadth_level=round(breadth_level, 6),
        breadth_accel_term=round(accel_term, 6),
        core_term=round(core_term, 6),
        propagation_raw=round(prop_val, 6),
        propagation_pass_requires_accel=not (core >= 0.5),
        breadth_accel_negative=accel_neg,
        interpretation=interp,
    )
    return ScoreAttribution(
        as_of_ms=as_of_ms,
        side=side,
        axes=axes,
        propagation=propagation,
        component_contributions=_contributions(components),
        evidence_families={
            e.family: e.passed for e in side_evidence
        },
    )


def enrich_raw_for_attribution(raw: dict[str, Any], side: str) -> dict[str, Any]:
    """Attach breadth/core intermediates for attribution without changing P3 scores."""
    out = dict(raw)
    components = raw["components_down"] if side == "DOWN" else raw["components_up"]
    prop = float(components.get("breadth_propagation", 0.0))
    out["breadth_propagation_decomposed"] = prop
    # Extract from propagation formula inversion is approximate; store explicit if we recompute.
    return out


def compare_scores(
    *,
    from_attr: ScoreAttribution,
    to_attr: ScoreAttribution,
    strength_from: str,
    strength_to: str,
) -> ScoreDelta:
    delta_comp = {
        k: round(to_attr.component_contributions.get(k, 0.0) - from_attr.component_contributions.get(k, 0.0), 6)
        for k in COMPONENT_WEIGHTS
    }
    drivers = sorted(
        (k for k, v in delta_comp.items() if v < -0.5),
        key=lambda k: delta_comp[k],
    )
    return ScoreDelta(
        from_ms=from_attr.as_of_ms,
        to_ms=to_attr.as_of_ms,
        score_from=from_attr.axes.composite_build_score,
        score_to=to_attr.axes.composite_build_score,
        delta_total=round(to_attr.axes.composite_build_score - from_attr.axes.composite_build_score, 6),
        delta_by_component=delta_comp,
        delta_persistence_axis=round(
            to_attr.axes.direction_persistence - from_attr.axes.direction_persistence, 6,
        ),
        delta_acceleration_axis=round(
            to_attr.axes.formation_acceleration - from_attr.axes.formation_acceleration, 6,
        ),
        strength_from=strength_from,
        strength_to=strength_to,
        downgrade_drivers=tuple(drivers),
    )
