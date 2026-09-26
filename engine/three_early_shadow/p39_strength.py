"""P3.9 strength derivation — optional core-in-breadth ablation."""
from __future__ import annotations

from typing import Any, Callable

from engine.three_early_shadow.p3_diagnostic import P3Diagnostic
from engine.three_early_shadow.p32_scoring import persistence_score, persistence_strength
from engine.three_early_shadow.p37_versions import (
    VersionSpec,
    _components,
    _legacy_score,
    persistence_satisfied,
)

CORE_IN_PROPAGATION_WEIGHT = 0.15


def ablate_core_from_breadth_propagation(components: dict[str, float]) -> dict[str, float]:
    """Remove the explicit core term mixed into breadth_propagation; keep core_confirmation."""
    out = dict(components)
    core = float(out.get("core_confirmation", 0.0))
    prop = float(out.get("breadth_propagation", 0.0))
    out["breadth_propagation"] = max(0.0, min(1.0, prop - CORE_IN_PROPAGATION_WEIGHT * core))
    return out


def derive_strength(
    cp: P3Diagnostic,
    checkpoints: tuple[P3Diagnostic, ...],
    spec: VersionSpec,
    params: dict[str, Any],
    *,
    transform: Callable[[dict[str, float]], dict[str, float]] | None = None,
) -> str:
    components = _components(cp)
    if transform is not None:
        components = transform(components)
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
