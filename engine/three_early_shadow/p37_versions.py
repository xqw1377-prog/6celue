"""P3.7 frozen strength/persistence version specs (V0–V3)."""
from __future__ import annotations

from dataclasses import dataclass
from statistics import median
from typing import Any

from engine.three_early_shadow.p32_scoring import (
    PERSISTENCE_WEIGHTS,
    persistence_score,
    persistence_strength,
)
from engine.three_early_shadow.p3_diagnostic import P3Diagnostic

P37_VERSIONS = ("V0", "V1", "V2", "V3")


@dataclass(frozen=True)
class VersionSpec:
    version_id: str
    strength_axis: str
    persistence_mode: str
    early_confirmed_threshold: float
    persistence_checkpoints: int
    persistence_minutes: int
    htf_pressure_floor: float
    htf_min_minutes: int

    def to_dict(self) -> dict[str, Any]:
        return {
            "version_id": self.version_id,
            "strength_axis": self.strength_axis,
            "persistence_mode": self.persistence_mode,
            "early_confirmed_threshold": self.early_confirmed_threshold,
            "persistence_checkpoints": self.persistence_checkpoints,
            "persistence_minutes": self.persistence_minutes,
            "htf_pressure_floor": self.htf_pressure_floor,
            "htf_min_minutes": self.htf_min_minutes,
        }


def frozen_versions(calibrated_threshold: float = 65.0) -> dict[str, VersionSpec]:
    return {
        "V0": VersionSpec(
            "V0", "composite_legacy", "checkpoint_15m", 70.0, 2, 30, 0.0, 0,
        ),
        "V1": VersionSpec(
            "V1", "persistence_axis_legacy_70", "checkpoint_15m", 70.0, 2, 30, 0.0, 0,
        ),
        "V2": VersionSpec(
            "V2", "persistence_axis_recalibrated", "actual_minutes", calibrated_threshold, 0, 30, 0.0, 0,
        ),
        "V3": VersionSpec(
            "V3", "persistence_axis_recalibrated", "htf_accumulation_short_confirm",
            calibrated_threshold, 1, 15, 0.40, 60,
        ),
    }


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


def _components(cp: P3Diagnostic) -> dict[str, float]:
    if cp.side == "DOWN":
        return dict(cp.build_down.components)
    if cp.side == "UP":
        return dict(cp.build_up.components)
    return dict(cp.build_down.components)


def _intersection(cp: P3Diagnostic) -> bool:
    fam = {e.family: e.passed for e in cp.evidence if e.side == cp.side}
    return bool(fam.get("structure") and fam.get("propagation_hold") and fam.get("behavior"))


def _persistence_minutes(checkpoints: tuple[P3Diagnostic, ...], side: str) -> int:
    run = 0
    best = 0
    for cp in checkpoints:
        if cp.side == side and _intersection(cp):
            run += 15
            best = max(best, run)
        else:
            run = 0
    return best


def _htf_minutes(checkpoints: tuple[P3Diagnostic, ...], side: str, floor: float) -> int:
    run = 0
    best = 0
    for cp in checkpoints:
        comp = _components(cp)
        if cp.side == side and (
            float(comp.get("daily_pressure", 0.0)) >= floor
            and float(comp.get("four_hour_pressure", 0.0)) >= floor
        ):
            run += 15
            best = max(best, run)
        else:
            run = 0
    return best


def persistence_satisfied(
    cp: P3Diagnostic,
    checkpoints: tuple[P3Diagnostic, ...],
    spec: VersionSpec,
) -> bool:
    side = cp.side
    idx = next((i for i, c in enumerate(checkpoints) if c.as_of_ms == cp.as_of_ms), None)
    if idx is None:
        return False
    prefix = checkpoints[: idx + 1]
    if spec.persistence_mode == "checkpoint_15m":
        streak = 0
        for c in prefix:
            if c.side == side and _intersection(c):
                streak += 1
            elif c.side == side:
                streak = 0
        return streak >= spec.persistence_checkpoints
    if spec.persistence_mode == "actual_minutes":
        return _persistence_minutes(prefix, side) >= spec.persistence_minutes
    if spec.persistence_mode == "htf_accumulation_short_confirm":
        htf = _htf_minutes(prefix, side, spec.htf_pressure_floor)
        short = any(c.side == side and _intersection(c) for c in prefix[-1:])
        return htf >= spec.htf_min_minutes and short
    return False


def derive_strength(
    cp: P3Diagnostic,
    checkpoints: tuple[P3Diagnostic, ...],
    spec: VersionSpec,
    params: dict[str, Any],
) -> str:
    components = _components(cp)
    if spec.strength_axis == "composite_legacy":
        score = _legacy_score(components)
    else:
        score = persistence_score(components)
    p_params = dict(params)
    p_params["early_confirmed_score"] = float(spec.early_confirmed_threshold)
    need = spec.persistence_checkpoints if spec.persistence_mode == "checkpoint_15m" else 1
    ok = persistence_satisfied(cp, checkpoints, spec)
    return persistence_strength(
        score,
        evidence_complete=cp.evidence_complete,
        persistence=need if ok else 0,
        params={**p_params, "evidence_persistence_checkpoints": need},
    )


def calibrate_threshold(
    train_macros: list[dict[str, Any]],
    checkpoints_by_macro: dict[str, tuple[P3Diagnostic, ...]],
    *,
    default: float = 65.0,
) -> float:
    scores: list[float] = []
    for row in train_macros:
        cps = checkpoints_by_macro.get(row["macro_regime_id"], ())
        side = row["side"]
        for cp in cps:
            if cp.side != side or not _intersection(cp):
                continue
            scores.append(persistence_score(_components(cp)))
            break
    if not scores:
        return default
    return round(float(median(scores)) * 0.95, 2)
