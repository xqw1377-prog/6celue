"""P3.6: same-input derivation of P3 vs P3.2 strength at 20:45.

Does not change thresholds. Closes whether EARLY_CONFIRMED vs BUILDING
is uniquely determined by the published strength-split contract.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from engine.three_early_shadow.p3_replay import checkpoint_range, load_preregistration, run_timeline
from engine.three_early_shadow.p32_replay import P32Flags, load_p32_preregistration, run_timeline_p32
from engine.three_early_shadow.p32_scoring import (
    ACCELERATION_WEIGHTS,
    PERSISTENCE_WEIGHTS,
    persistence_strength,
)

T_2015 = 1_789_042_500_000
T_2030 = 1_789_043_400_000
T_2045 = 1_789_044_300_000
T_2054 = 1_789_044_844_466


@dataclass(frozen=True)
class StrengthTrace:
    as_of_ms: int
    experiment: str
    side: str
    strength: str
    evidence_complete: bool
    evidence_persistence: int
    score_used: float
    score_name: str
    early_confirmed_threshold: float
    persistence_need: int
    components: dict[str, float]
    persistence_score: float | None
    acceleration_score: float | None
    composite_legacy_score: float | None
    clause_score_ge_early: bool
    clause_evidence_complete: bool
    clause_persistence: bool
    derived_strength: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _components(cp) -> dict[str, float]:
    if cp.side == "DOWN":
        return dict(cp.build_down.components)
    if cp.side == "UP":
        return dict(cp.build_up.components)
    return dict(cp.build_down.components)


def _legacy_score(components: dict[str, float]) -> float:
    weights = {
        "daily_pressure": 0.15,
        "four_hour_pressure": 0.25,
        "medium_structure": 0.15,
        "breadth_propagation": 0.15,
        "core_confirmation": 0.10,
        "behavior": 0.10,
        "participation": 0.10,
    }
    return round(100.0 * sum(weights[k] * components.get(k, 0.0) for k in weights), 6)


def _persistence_score(components: dict[str, float]) -> float:
    return round(100.0 * sum(PERSISTENCE_WEIGHTS[k] * components.get(k, 0.0) for k in PERSISTENCE_WEIGHTS), 6)


def _accel_score(components: dict[str, float]) -> float:
    return round(100.0 * sum(ACCELERATION_WEIGHTS[k] * components.get(k, 0.0) for k in ACCELERATION_WEIGHTS), 6)


def trace_p3(cp, params: dict[str, Any], *, experiment: str = "P3_BASELINE") -> StrengthTrace:
    components = _components(cp)
    score = float(cp.build_down.score if cp.side == "DOWN" else cp.build_up.score)
    need = int(params["evidence_persistence_checkpoints"])
    early = float(params["early_confirmed_score"])
    derived = persistence_strength(
        score, evidence_complete=cp.evidence_complete, persistence=cp.evidence_persistence, params=params,
    )
    return StrengthTrace(
        as_of_ms=cp.as_of_ms,
        experiment=experiment,
        side=cp.side,
        strength=cp.strength,
        evidence_complete=cp.evidence_complete,
        evidence_persistence=cp.evidence_persistence,
        score_used=score,
        score_name="composite_legacy",
        early_confirmed_threshold=early,
        persistence_need=need,
        components={k: round(float(v), 6) for k, v in components.items()},
        persistence_score=_persistence_score(components) if components else None,
        acceleration_score=_accel_score(components) if components else None,
        composite_legacy_score=_legacy_score(components) if components else None,
        clause_score_ge_early=score >= early,
        clause_evidence_complete=bool(cp.evidence_complete),
        clause_persistence=cp.evidence_persistence >= need,
        derived_strength=derived,
    )


def trace_p32(cp, params: dict[str, Any], *, experiment: str, use_persistence: bool) -> StrengthTrace:
    components = _components(cp)
    p_score = _persistence_score(components)
    legacy = _legacy_score(components)
    used = p_score if use_persistence else legacy
    name = "persistence_axis" if use_persistence else "composite_legacy"
    need = int(params["evidence_persistence_checkpoints"])
    early = float(params["early_confirmed_score"])
    derived = persistence_strength(
        used, evidence_complete=cp.evidence_complete, persistence=cp.evidence_persistence, params=params,
    )
    return StrengthTrace(
        as_of_ms=cp.as_of_ms,
        experiment=experiment,
        side=cp.side,
        strength=cp.strength,
        evidence_complete=cp.evidence_complete,
        evidence_persistence=cp.evidence_persistence,
        score_used=used,
        score_name=name,
        early_confirmed_threshold=early,
        persistence_need=need,
        components={k: round(float(v), 6) for k, v in components.items()},
        persistence_score=p_score,
        acceleration_score=_accel_score(components),
        composite_legacy_score=legacy,
        clause_score_ge_early=used >= early,
        clause_evidence_complete=bool(cp.evidence_complete),
        clause_persistence=cp.evidence_persistence >= need,
        derived_strength=derived,
    )


def close_2045_strength(*, cross=None, pressure=None) -> dict[str, Any]:
    p3_cfg = load_preregistration()
    p32_cfg = load_p32_preregistration()
    points = checkpoint_range(T_2015, T_2045, 15) + [T_2054]
    p3 = run_timeline(
        name="P3",
        checkpoints_ms=points,
        old_fast_probe_ms=T_2054,
        cross_rows=cross,
        pressure_rows=pressure,
    )
    combined = run_timeline_p32(
        name="COMBINED",
        checkpoints_ms=points,
        flags=P32Flags.combined(),
        old_fast_probe_ms=T_2054,
        cross_rows=cross,
        pressure_rows=pressure,
        prereg=p32_cfg,
    )
    arm_only = run_timeline_p32(
        name="ARM_ONLY",
        checkpoints_ms=points,
        flags=P32Flags.arm_only(),
        old_fast_probe_ms=T_2054,
        cross_rows=cross,
        pressure_rows=pressure,
        prereg=p32_cfg,
    )
    traces = []
    for tl, exp, persist in (
        (p3, "P3_BASELINE", False),
        (arm_only, "P32_ARM_ONLY", False),
        (combined, "P32_COMBINED", True),
    ):
        for cp in tl.checkpoints:
            if cp.as_of_ms not in {T_2030, T_2045}:
                continue
            if exp == "P3_BASELINE":
                traces.append(trace_p3(cp, p3_cfg["diagnostic_thresholds"], experiment=exp))
            else:
                traces.append(trace_p32(
                    cp, p32_cfg["diagnostic_thresholds"], experiment=exp, use_persistence=persist,
                ))
    t2045 = [t for t in traces if t.as_of_ms == T_2045]
    p3_2045 = next(t for t in t2045 if t.experiment == "P3_BASELINE")
    comb_2045 = next(t for t in t2045 if t.experiment == "P32_COMBINED")
    arm_2045 = next(t for t in t2045 if t.experiment == "P32_ARM_ONLY")
    unique = (
        p3_2045.derived_strength == p3_2045.strength
        and comb_2045.derived_strength == comb_2045.strength
        and arm_2045.derived_strength == arm_2045.strength
        and p3_2045.strength == "EARLY_CONFIRMED"
        and comb_2045.strength == "BUILDING"
    )
    reason = (
        "P3 and ARM_ONLY use composite_legacy against early_confirmed_score=70; "
        "COMBINED uses persistence_axis which drops acceleration families "
        "(breadth/core/participation). Same 20:45 components therefore split."
        if unique else "SEMANTIC_DRIFT: observed strength not uniquely implied by published clauses"
    )
    return {
        "status": "CONTRACT_DETERMINED" if unique else "SEMANTIC_DRIFT",
        "reason": reason,
        "p3_rule": (
            "strength(score=composite_legacy, complete, persistence>=2, early>=70)"
        ),
        "p32_combined_rule": (
            "strength(score=persistence_axis, complete=structure∧propagation_hold∧behavior, "
            "persistence>=2, early>=70)"
        ),
        "traces": [t.to_dict() for t in traces],
        "conclusion_2045": {
            "P3": p3_2045.strength,
            "P32_ARM_ONLY": arm_2045.strength,
            "P32_COMBINED": comb_2045.strength,
            "action_combined": next(
                c.candidate.candidate_action for c in combined.checkpoints if c.as_of_ms == T_2045
            ),
        },
    }
