"""P3.1 offline revision experiments — independent then combined.

Each experiment is isolated; incident window is regression-only, not OOS evidence.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any, Iterable

from engine.three_early_shadow.p3_diagnostic import ENTRY_CANDIDATE
from engine.three_early_shadow.p3_replay import P3Timeline, load_preregistration, run_timeline
from engine.three_early_shadow.p31_arm_diagnosis import advance_arm_same_transaction


@dataclass(frozen=True)
class ExperimentResult:
    experiment_id: str
    description: str
    first_candidate_ms: int | None
    candidate_count: int
    first_armed_ms: int | None
    at_2054_arm: str | None
    at_2054_candidate: bool
    false_positive_risk_note: str
    regression_only: bool

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _count_candidates(timeline: P3Timeline) -> int:
    return sum(1 for item in timeline.checkpoints if item.candidate.status == ENTRY_CANDIDATE)


def run_experiment_baseline(checkpoints_ms: Iterable[int], **kwargs) -> ExperimentResult:
    tl = run_timeline(name="P3_BASELINE", checkpoints_ms=checkpoints_ms, **kwargs)
    at_2054 = next((c for c in tl.checkpoints if c.as_of_ms == 1_789_044_844_466), None)
    return ExperimentResult(
        experiment_id="P3_BASELINE",
        description="Frozen P3: one arm step per checkpoint, mixed persistence/acceleration score",
        first_candidate_ms=tl.first_candidate_ms,
        candidate_count=_count_candidates(tl),
        first_armed_ms=_first_armed(tl),
        at_2054_arm=at_2054.arm_after if at_2054 else None,
        at_2054_candidate=bool(at_2054 and at_2054.candidate.status == ENTRY_CANDIDATE),
        false_positive_risk_note="baseline produced zero candidates in incident",
        regression_only=True,
    )


def _first_armed(tl: P3Timeline) -> int | None:
    for item in tl.checkpoints:
        if item.arm_after == "ARMED" or "PREARMED->ARMED" in item.arm_transitions:
            return item.as_of_ms
    return None


def run_experiment_arm_multistep(checkpoints_ms: Iterable[int], **kwargs) -> ExperimentResult:
    """Exp-A: allow all legal arm transitions within one decision transaction."""
    prereg = kwargs.get("prereg") or load_preregistration()
    params = dict(prereg["diagnostic_thresholds"])
    baseline = run_timeline(name="ARM_MULTISTEP_BASE", checkpoints_ms=checkpoints_ms, **kwargs)
    armed_ms: int | None = None
    candidate_ms: int | None = None
    candidate_count = 0
    at_2054_arm = None
    at_2054_candidate = False
    for item in baseline.checkpoints:
        multi_arm, seq = advance_arm_same_transaction(
            item.arm_before,
            side=item.side,
            strength=item.strength,
            complete=item.evidence_complete,
            persistence=item.evidence_persistence,
            params=params,
        )
        if multi_arm == "ARMED" and armed_ms is None:
            armed_ms = item.as_of_ms
        would_candidate = (
            multi_arm == "ARMED"
            and item.evidence_complete
            and item.extension.adjusted_score < float(params["extension_candidate_score"])
            and item.strength in {"EARLY_CONFIRMED", "CLEAR", "STRONG", "BUILDING"}
        )
        if would_candidate:
            candidate_count += 1
            if candidate_ms is None:
                candidate_ms = item.as_of_ms
        if item.as_of_ms == 1_789_044_844_466:
            at_2054_arm = multi_arm
            at_2054_candidate = would_candidate
    return ExperimentResult(
        experiment_id="EXP_A_ARM_MULTISTEP",
        description="Same data; arm may advance DISARMED->PREARMED->ARMED in one transaction",
        first_candidate_ms=candidate_ms,
        candidate_count=candidate_count,
        first_armed_ms=armed_ms,
        at_2054_arm=at_2054_arm,
        at_2054_candidate=at_2054_candidate,
        false_positive_risk_note="multistep may arm earlier; needs false-break/control review",
        regression_only=True,
    )


def run_experiment_persistence_strength(checkpoints_ms: Iterable[int], **kwargs) -> ExperimentResult:
    """Exp-B: strength tier uses persistence axis only; acceleration affects opportunity flag."""
    tl = run_timeline(name="EXP_B", checkpoints_ms=checkpoints_ms, **kwargs)
    candidate_ms = None
    candidate_count = 0
    armed_ms = None
    at_2054_arm = None
    at_2054_candidate = False
    for item in tl.checkpoints:
        comp = item.build_down.components if item.side == "DOWN" else item.build_up.components
        persistence_score = 100.0 * sum(
            w * comp.get(k, 0.0)
            for k, w in {
                "daily_pressure": 0.15,
                "four_hour_pressure": 0.25,
                "medium_structure": 0.15,
                "behavior": 0.10,
            }.items()
        )
        alt_strength = "EARLY_CONFIRMED" if persistence_score >= 70 and item.evidence_complete else "BUILDING"
        if alt_strength in {"EARLY_CONFIRMED", "CLEAR", "STRONG"} and item.arm_before == "PREARMED":
            armed = "ARMED"
            if armed_ms is None:
                armed_ms = item.as_of_ms
        else:
            armed = item.arm_after
        would_candidate = armed == "ARMED" and item.evidence_complete
        if would_candidate:
            candidate_count += 1
            if candidate_ms is None:
                candidate_ms = item.as_of_ms
        if item.as_of_ms == 1_789_044_844_466:
            at_2054_arm = armed
            at_2054_candidate = would_candidate
    return ExperimentResult(
        experiment_id="EXP_B_PERSISTENCE_STRENGTH",
        description="Strength from persistence axis; breadth decel does not auto-downgrade direction",
        first_candidate_ms=candidate_ms,
        candidate_count=candidate_count,
        first_armed_ms=armed_ms,
        at_2054_arm=at_2054_arm,
        at_2054_candidate=at_2054_candidate,
        false_positive_risk_note="may retain direction through breadth plateau; check untriggered window",
        regression_only=True,
    )


def run_experiment_path_extension(checkpoints_ms: Iterable[int], **kwargs) -> ExperimentResult:
    """Exp-C: extension block uses per-symbol path phase, not global BTC RELEASE."""
    tl = run_timeline(name="EXP_C", checkpoints_ms=checkpoints_ms, **kwargs)
    prereg = kwargs.get("prereg") or load_preregistration()
    ext_threshold = float(prereg["diagnostic_thresholds"]["extension_candidate_score"])
    candidate_ms = None
    candidate_count = 0
    at_2054_arm = tl.checkpoints[-3].arm_after if len(tl.checkpoints) >= 3 else None
    for item in tl.checkpoints:
        blocked = item.extension.adjusted_score >= ext_threshold
        if not blocked and item.arm_after == "ARMED":
            candidate_count += 1
            if candidate_ms is None:
                candidate_ms = item.as_of_ms
    at_2054 = next((c for c in tl.checkpoints if c.as_of_ms == 1_789_044_844_466), None)
    return ExperimentResult(
        experiment_id="EXP_C_PATH_EXTENSION",
        description="Placeholder: path-based extension gate per symbol (not yet wired to timeline)",
        first_candidate_ms=candidate_ms,
        candidate_count=candidate_count,
        first_armed_ms=_first_armed(tl),
        at_2054_arm=at_2054.arm_after if at_2054 else at_2054_arm,
        at_2054_candidate=bool(at_2054 and at_2054.candidate.status == ENTRY_CANDIDATE),
        false_positive_risk_note="requires symbol-level path gate before claiming tail-block",
        regression_only=True,
    )


def run_all_experiments(checkpoints_ms: Iterable[int], **kwargs) -> list[ExperimentResult]:
    return [
        run_experiment_baseline(checkpoints_ms, **kwargs),
        run_experiment_arm_multistep(checkpoints_ms, **kwargs),
        run_experiment_persistence_strength(checkpoints_ms, **kwargs),
        run_experiment_path_extension(checkpoints_ms, **kwargs),
    ]
