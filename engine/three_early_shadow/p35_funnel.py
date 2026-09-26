"""P3.5 funnel occupancy extracted from a COMBINED timeline."""
from __future__ import annotations

from collections import Counter
from dataclasses import asdict, dataclass
from typing import Any

from engine.three_early_shadow.p3_diagnostic import ENTRY_CANDIDATE, P3Diagnostic

FUNNEL_FAIL_BUILD = "BUILD_GATE"
FUNNEL_FAIL_EVIDENCE = "EVIDENCE_INTERSECTION"
FUNNEL_FAIL_EARLY = "EARLY_CONFIRMED_GATE"
FUNNEL_FAIL_PREARM = "PREARM_GATE"
FUNNEL_FAIL_ARM = "ARM_GATE"
FUNNEL_FAIL_CANDIDATE = "CANDIDATE_GATES"


@dataclass(frozen=True)
class FunnelReport:
    checkpoint_count: int
    peak_score_up: float
    peak_score_down: float
    peak_velocity_up: float
    peak_velocity_down: float
    minutes_weak: int
    minutes_building: int
    minutes_early_confirmed: int
    minutes_prearmed: int
    minutes_armed: int
    prearmed_arrivals: int
    armed_arrivals: int
    candidate_count: int
    evidence_pass_counts: dict[str, int]
    evidence_intersection_count: int
    first_blocker_counts: dict[str, int]
    first_blocker: str | None
    first_funnel_fail: str | None
    operational_breakout_hits: tuple[str, ...]
    transitions: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            **asdict(self),
            "operational_breakout_hits": list(self.operational_breakout_hits),
            "transitions": list(self.transitions),
        }


def first_funnel_fail(report_like: FunnelReport) -> str | None:
    if report_like.candidate_count > 0:
        return None
    if report_like.minutes_building == 0:
        return FUNNEL_FAIL_BUILD
    if report_like.evidence_intersection_count == 0:
        return FUNNEL_FAIL_EVIDENCE
    if report_like.minutes_early_confirmed == 0:
        return FUNNEL_FAIL_EARLY
    if report_like.prearmed_arrivals == 0 and report_like.minutes_prearmed == 0:
        return FUNNEL_FAIL_PREARM
    if report_like.armed_arrivals == 0 and report_like.minutes_armed == 0:
        return FUNNEL_FAIL_ARM
    return FUNNEL_FAIL_CANDIDATE


def extract_funnel(checkpoints: tuple[P3Diagnostic, ...], *, step_minutes: int = 15) -> FunnelReport:
    if not checkpoints:
        empty = FunnelReport(
            0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, 0, {}, 0, {}, None, FUNNEL_FAIL_BUILD, (), (),
        )
        return empty
    scores_up = [c.build_up.score for c in checkpoints]
    scores_down = [c.build_down.score for c in checkpoints]
    vel_up = [c.build_up.fast_velocity for c in checkpoints]
    vel_down = [c.build_down.fast_velocity for c in checkpoints]
    weak = sum(1 for c in checkpoints if c.strength == "WEAK")
    building = sum(1 for c in checkpoints if c.strength in {"BUILDING", "EARLY_CONFIRMED", "CLEAR", "STRONG"})
    early = sum(1 for c in checkpoints if c.strength in {"EARLY_CONFIRMED", "CLEAR", "STRONG"})
    pre = sum(1 for c in checkpoints if c.arm_after in {"PREARMED", "ARMED", "CONSUMED"})
    armed = sum(1 for c in checkpoints if c.arm_after in {"ARMED", "CONSUMED"})
    pre_arr = sum(1 for c in checkpoints if any(t.startswith("DISARMED->PREARMED") for t in c.arm_transitions))
    arm_arr = sum(1 for c in checkpoints if any("PREARMED->ARMED" in t for t in c.arm_transitions))
    fam: Counter[str] = Counter()
    intersection = 0
    blockers: Counter[str] = Counter()
    first_blocker = None
    breaks: list[str] = []
    trans: list[str] = []
    for cp in checkpoints:
        families = {e.family: e.passed for e in cp.evidence if e.side == cp.side}
        for name, passed in families.items():
            if passed:
                fam[name] += 1
        if families.get("structure") and families.get("propagation_hold") and families.get("behavior"):
            intersection += 1
        if cp.candidate.status != ENTRY_CANDIDATE and cp.candidate.block_reasons:
            reason = cp.candidate.block_reasons[0]
            blockers[reason] += 1
            if first_blocker is None:
                first_blocker = reason
        if cp.operational_breakout not in {"", "NONE"}:
            breaks.append(f"{cp.operational_breakout}@{cp.as_of_ms}")
        trans.extend(cp.arm_transitions)
    candidate_count = sum(1 for c in checkpoints if c.candidate.status == ENTRY_CANDIDATE)
    draft = FunnelReport(
        checkpoint_count=len(checkpoints),
        peak_score_up=round(max(scores_up), 6),
        peak_score_down=round(max(scores_down), 6),
        peak_velocity_up=round(max(vel_up), 6),
        peak_velocity_down=round(max(vel_down), 6),
        minutes_weak=weak * step_minutes,
        minutes_building=building * step_minutes,
        minutes_early_confirmed=early * step_minutes,
        minutes_prearmed=pre * step_minutes,
        minutes_armed=armed * step_minutes,
        prearmed_arrivals=pre_arr,
        armed_arrivals=arm_arr,
        candidate_count=candidate_count,
        evidence_pass_counts=dict(fam),
        evidence_intersection_count=intersection,
        first_blocker_counts=dict(blockers),
        first_blocker=first_blocker,
        first_funnel_fail=None,
        operational_breakout_hits=tuple(breaks),
        transitions=tuple(trans),
    )
    return FunnelReport(
        checkpoint_count=draft.checkpoint_count,
        peak_score_up=draft.peak_score_up,
        peak_score_down=draft.peak_score_down,
        peak_velocity_up=draft.peak_velocity_up,
        peak_velocity_down=draft.peak_velocity_down,
        minutes_weak=draft.minutes_weak,
        minutes_building=draft.minutes_building,
        minutes_early_confirmed=draft.minutes_early_confirmed,
        minutes_prearmed=draft.minutes_prearmed,
        minutes_armed=draft.minutes_armed,
        prearmed_arrivals=draft.prearmed_arrivals,
        armed_arrivals=draft.armed_arrivals,
        candidate_count=draft.candidate_count,
        evidence_pass_counts=draft.evidence_pass_counts,
        evidence_intersection_count=draft.evidence_intersection_count,
        first_blocker_counts=draft.first_blocker_counts,
        first_blocker=draft.first_blocker,
        first_funnel_fail=first_funnel_fail(draft),
        operational_breakout_hits=draft.operational_breakout_hits,
        transitions=draft.transitions,
    )
