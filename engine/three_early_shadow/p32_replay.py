"""P3.2 shadow replay: Arm fix + strength split. Extension model unchanged from P3."""
from __future__ import annotations

import json
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Iterable

from engine.three_early_shadow.p3_diagnostic import (
    ENTRY_CANDIDATE,
    EXECUTION_NOT_EVALUATED,
    NO_CANDIDATE,
    P3Diagnostic,
    make_shadow_intent_id,
    raw_diagnostic,
    score_velocity,
)
from engine.three_early_shadow.p3_replay import (
    P3Timeline,
    _phase,
    group_cross_market,
    load_cross_market,
    load_market_dataset,
    load_preregistration,
)
from engine.three_early_shadow.p32_arm import PrearmRegistration, advance_arm_p32
from engine.three_early_shadow.p32_scoring import (
    build_strength_axes,
    minimum_evidence_complete,
    propagation_split,
    split_propagation_evidence,
)
from engine.three_early_shadow.pressure import pressure_snapshot

P32_VERSION = "three-early-p32-shadow-v1-20260911"
PREREG_PATH = (
    Path(__file__).resolve().parents[2] / "tests" / "fixtures" / "three_early" / "p32_preregistration.json"
)


def load_p32_preregistration(path: Path | None = None) -> dict[str, Any]:
    target = path or PREREG_PATH
    return json.loads(target.read_text(encoding="utf-8"))


@dataclass(frozen=True)
class P32Flags:
    arm_multistep: bool = False
    early_prearm: bool = False
    strength_split: bool = False
    experiment_id: str = "P3_BASELINE"

    @classmethod
    def baseline(cls) -> "P32Flags":
        return cls(experiment_id="P3_BASELINE")

    @classmethod
    def arm_only(cls) -> "P32Flags":
        return cls(arm_multistep=True, early_prearm=True, experiment_id="P32_ARM_ONLY")

    @classmethod
    def strength_only(cls) -> "P32Flags":
        return cls(strength_split=True, experiment_id="P32_STRENGTH_ONLY")

    @classmethod
    def combined(cls) -> "P32Flags":
        return cls(
            arm_multistep=True,
            early_prearm=True,
            strength_split=True,
            experiment_id="P32_COMBINED",
        )


@dataclass
class ReplayState:
    arm: str = "DISARMED"
    prearm: PrearmRegistration | None = None
    evidence_streak: dict[str, int] = None  # type: ignore[assignment]
    last_processed_as_of_ms: int | None = None
    emitted_intent_ids: set[str] = None  # type: ignore[assignment]

    def __post_init__(self) -> None:
        if self.evidence_streak is None:
            self.evidence_streak = {"UP": 0, "DOWN": 0}
        if self.emitted_intent_ids is None:
            self.emitted_intent_ids = set()


def _enrich_raw_breadth(raw: dict, grouped: dict, as_of_ms: int) -> dict:
    from engine.three_early_shadow.p3_diagnostic import _returns_by_symbol

    out = dict(raw)
    r15 = _returns_by_symbol(grouped, as_of_ms=as_of_ms, lookback_ms=15 * 60 * 1000)
    r15p = _returns_by_symbol(
        grouped, as_of_ms=as_of_ms - 15 * 60 * 1000, lookback_ms=15 * 60 * 1000,
    )
    universe = [v for s, v in r15.items() if s != "BTCUSDT"]
    prior_u = [v for s, v in r15p.items() if s != "BTCUSDT"]
    out["breadth_down"] = sum(v < 0 for v in universe) / len(universe) if universe else 0.0
    out["breadth_up"] = sum(v > 0 for v in universe) / len(universe) if universe else 0.0
    prior_down = sum(v < 0 for v in prior_u) / len(prior_u) if prior_u else 0.0
    prior_up = sum(v > 0 for v in prior_u) / len(prior_u) if prior_u else 0.0
    out["breadth_down_accel"] = out["breadth_down"] - prior_down
    out["breadth_up_accel"] = out["breadth_up"] - prior_up
    core = [r15[s] for s in ("ETHUSDT", "SOLUSDT", "BNBUSDT") if s in r15]
    out["core_down"] = max(-min(core, default=0.0), 0.0) if core else 0.0
    out["core_up"] = max(max(core, default=0.0), 0.0) if core else 0.0
    return out


def run_timeline_p32(
    *,
    name: str,
    checkpoints_ms: Iterable[int],
    flags: P32Flags,
    old_fast_probe_ms: int | None = None,
    cross_rows=None,
    pressure_rows=None,
    prereg: dict[str, Any] | None = None,
    initial_state: ReplayState | None = None,
    ablation: str | None = None,
) -> P32Timeline:
    config = prereg or load_p32_preregistration()
    params = dict(config["diagnostic_thresholds"])
    if ablation == "RELAX_BUILD":
        params["building_score"] = 40.0
    elif ablation == "RELAX_PERSISTENCE":
        params["evidence_persistence_checkpoints"] = 1
    cross = cross_rows or load_cross_market()
    grouped = group_cross_market(cross)
    btc_pressure = pressure_rows or load_market_dataset()
    state = initial_state or ReplayState()
    points = [int(p) for p in checkpoints_ms]

    score_history: list[tuple[int, float, float]] = []
    breakout_state: tuple[str, int] | None = None
    prior_phase = "LATENT"
    output: list[P3Diagnostic] = []

    for as_of_ms in points:
        reevaluation = state.last_processed_as_of_ms == as_of_ms
        if (
            breakout_state is not None
            and as_of_ms - breakout_state[1]
            > int(params.get("fresh_breakout_checkpoints", 2)) * 15 * 60 * 1000
        ):
            breakout_state = None
        pressure_cut = tuple(
            row for row in btc_pressure
            if as_of_ms - 10 * 24 * 60 * 60 * 1000 <= row.arrival_time_ms <= as_of_ms
        )
        pressure = pressure_snapshot(
            pressure_cut,
            as_of_ms=as_of_ms,
            arrival_assumption_ms=int(config["data"]["assumed_arrival_delay_ms"]),
        )
        raw = _enrich_raw_breadth(
            raw_diagnostic(
                as_of_ms=as_of_ms,
                pressure=pressure,
                rows_by_symbol=grouped,
                params=params,
                previous_scores=score_history,
                prior_breakout=breakout_state,
            ),
            grouped,
            as_of_ms,
        )
        if not reevaluation:
            current_scores = (float(raw["score_up"]), float(raw["score_down"]))
            score_history.append((as_of_ms, current_scores[0], current_scores[1]))

        side = str(raw["side"])
        components = raw["components_down"] if side == "DOWN" else raw["components_up"]
        breadth = float(raw.get("breadth_down" if side == "DOWN" else "breadth_up", 0.0))
        breadth_accel = float(raw.get("breadth_down_accel" if side == "DOWN" else "breadth_up_accel", 0.0))
        core = float(raw.get("core_down" if side == "DOWN" else "core_up", 0.0))
        prop = propagation_split(side=side, breadth_level=breadth, breadth_accel=breadth_accel, core_aligned=core)

        side_legacy_ev = [e for e in raw["evidence"] if e.side == side]
        struct_ev = next((e for e in side_legacy_ev if e.family == "structure"), None)
        beh_ev = next((e for e in side_legacy_ev if e.family == "behavior"), None)
        structure_pass = bool(struct_ev and struct_ev.passed)
        behavior_pass = bool(beh_ev and beh_ev.passed)
        if ablation == "RELAX_STRUCTURE":
            structure_pass = True
        elif ablation == "RELAX_BEHAVIOR":
            behavior_pass = True
        elif ablation == "RELAX_PROPAGATION":
            prop = replace(prop, coverage_hold=True, hold_reason="ablation_relaxed")
        evidence = split_propagation_evidence(
            side=side,
            structure_pass=structure_pass,
            structure_value=float(struct_ev.raw_value if struct_ev else 0.0),
            propagation=prop,
            behavior_pass=behavior_pass,
            behavior_value=float(beh_ev.raw_value if beh_ev else 0.0),
        ) if flags.strength_split else tuple(raw["evidence"])

        complete = minimum_evidence_complete(evidence, side) if flags.strength_split else (
            side in {"UP", "DOWN"} and sum(e.passed for e in evidence if e.side == side) >= 3
        )
        if not reevaluation and side in state.evidence_streak:
            if complete:
                state.evidence_streak[side] += 1
            else:
                state.evidence_streak[side] = 0
            other = "DOWN" if side == "UP" else "UP"
            state.evidence_streak[other] = 0
        persistence = state.evidence_streak.get(side, 0)

        axes = build_strength_axes(
            components=components,
            evidence_complete=complete,
            persistence=persistence,
            params=params,
            use_persistence_for_strength=flags.strength_split,
        )
        strength = axes.persistence_strength if flags.strength_split else _legacy_strength(
            axes.composite_legacy_score, complete, persistence, params,
        )

        fast = score_velocity(
            score_history, (axes.composite_legacy_score, axes.composite_legacy_score),
            as_of_ms=as_of_ms, horizon_ms=15 * 60 * 1000,
        ) if score_history else (0.0, 0.0)

        if raw["breakout"] in {"UP", "DOWN"}:
            if breakout_state is None or breakout_state[0] != raw["breakout"]:
                breakout_state = (str(raw["breakout"]), as_of_ms)
        phase = _phase(
            as_of_ms=as_of_ms,
            strength=strength,
            breakout=str(raw["breakout"]),
            side=side,
            breakout_state=breakout_state,
            extension_score=float(raw["extension"].adjusted_score),
            evidence_count=sum(1 for e in evidence if e.side == side and e.passed),
            btc15_ret=float(raw["btc15_ret"]),
            prior_phase=prior_phase,
            params=params,
        )

        arm_before = state.arm
        invalidation = raw["support"] if side == "UP" else raw["resistance"] if side == "DOWN" else None
        arm_transitions: tuple[str, ...] = ()
        if not reevaluation:
            if flags.arm_multistep or flags.early_prearm:
                state.arm, arm_transitions, state.prearm = advance_arm_p32(
                    state.arm,
                    side=side,
                    strength=strength,
                    evidence_complete=complete,
                    persistence=persistence,
                    persistence_score=axes.persistence_score,
                    structure_pass=structure_pass if flags.strength_split else bool(struct_ev and struct_ev.passed),
                    invalidation=float(invalidation) if invalidation is not None else None,
                    as_of_ms=as_of_ms,
                    params=params,
                    multistep=flags.arm_multistep,
                    early_prearm=flags.early_prearm,
                    prearm=state.prearm,
                )
            else:
                arm_transitions = _legacy_arm_step(
                    state, side, strength, complete, persistence, params,
                )

        blockers: list[str] = []
        if not complete:
            blockers.append("MINIMUM_EVIDENCE_INCOMPLETE")
        if float(raw["extension"].adjusted_score) >= float(params["extension_candidate_score"]):
            blockers.append("EXTENSION_HIGH")
        if state.arm == "CONSUMED":
            blockers.append("ARM_CONSUMED")
        if state.arm != "ARMED":
            blockers.append("ARM_NOT_ARMED")
        if flags.strength_split and not axes.acceleration_gate_open:
            blockers.append("ACCELERATION_GATE_CLOSED")

        action = ""
        starter = phase in {"RELEASE", "EXPANSION", "TRIGGER_READY", "ACCUMULATING"}
        if not blockers and invalidation is not None:
            if phase == "RELOAD":
                action = "RELOAD_ENTRY"
            elif strength == "EARLY_CONFIRMED" and starter:
                action = "EARLY_ENTRY"
            elif strength in {"CLEAR", "STRONG"} and phase in {"RELEASE", "EXPANSION"}:
                action = "NORMAL_ENTRY"
        if (
            not action
            and state.arm == "ARMED"
            and complete
            and invalidation is not None
            and "EXTENSION_HIGH" not in blockers
            and strength == "BUILDING"
            and (not flags.strength_split or axes.acceleration_gate_open)
        ):
            action = "PROBE"

        shadow_intent = ""
        status = NO_CANDIDATE
        if action and not reevaluation and state.arm == "ARMED":
            shadow_intent = make_shadow_intent_id(
                as_of_ms=as_of_ms, side=side, action=action, invalidation=invalidation,
            )
            if shadow_intent not in state.emitted_intent_ids:
                status = ENTRY_CANDIDATE
                state.emitted_intent_ids.add(shadow_intent)
                state.arm = "CONSUMED"
                arm_transitions = (*arm_transitions, "ARMED->CONSUMED:SHADOW_CANDIDATE_EMITTED")
                blockers = []
            else:
                blockers.append("DUPLICATE_CANDIDATE_SUPPRESSED")

        from engine.three_early_shadow.p3_diagnostic import BuildSide, CandidateDiagnostic

        diagnostic = P3Diagnostic(
            as_of_ms=as_of_ms,
            build_up=BuildSide("UP", float(raw["score_up"]), fast[0], 0, 0, raw["components_up"]),
            build_down=BuildSide("DOWN", float(raw["score_down"]), fast[1], 0, 0, raw["components_down"]),
            side=side,
            strength=strength,
            phase=phase,
            extension=raw["extension"],
            evidence=evidence,
            evidence_complete=complete,
            evidence_persistence=persistence,
            arm_before=arm_before,
            arm_after=state.arm,
            arm_transitions=arm_transitions,
            candidate=CandidateDiagnostic(
                status=status,
                candidate_action=action,
                candidate_time_ms=as_of_ms if status == ENTRY_CANDIDATE else 0,
                invalidation_level=float(invalidation) if invalidation is not None else None,
                shadow_intent_id=shadow_intent,
                execution_order_id="",
                execution_status=EXECUTION_NOT_EVALUATED,
                block_reasons=tuple(dict.fromkeys(blockers)),
            ),
            registered_support=float(raw["support"]) if raw["support"] is not None else None,
            registered_resistance=float(raw["resistance"]) if raw["resistance"] is not None else None,
            operational_breakout=str(raw["breakout"]),
            input_hash=str(raw["input_hash"]),
            p3_version=P32_VERSION,
        )
        output.append(diagnostic)
        prior_phase = phase
        state.last_processed_as_of_ms = as_of_ms

    first_candidate = next((c.as_of_ms for c in output if c.candidate.status == ENTRY_CANDIDATE), None)
    first_early = next(
        (c.as_of_ms for c in output if c.strength in {"EARLY_CONFIRMED", "CLEAR", "STRONG"}), None,
    )
    first_building = next((c.as_of_ms for c in output if c.strength != "WEAK"), None)
    lead = None
    if first_candidate and old_fast_probe_ms:
        lead = round((old_fast_probe_ms - first_candidate) / 60000.0, 3)
    return P32Timeline(
        name=name,
        flags=flags,
        checkpoints=tuple(output),
        first_building_ms=first_building,
        first_early_confirmed_ms=first_early,
        first_candidate_ms=first_candidate,
        old_fast_probe_ms=old_fast_probe_ms,
        candidate_lead_minutes=lead,
        failure_notes=_failure_notes(output),
    )


def _legacy_strength(score: float, complete: bool, persistence: int, params: dict) -> str:
    from engine.three_early_shadow.p3_replay import _strength
    return _strength(score, complete, persistence, params)


def _legacy_arm_step(
    state: ReplayState,
    side: str,
    strength: str,
    complete: bool,
    persistence: int,
    params: dict,
) -> tuple[str, ...]:
    transitions: list[str] = []
    arm = state.arm
    if arm in {"DISARMED", "PREARMED", "ARMED"}:
        if side not in {"UP", "DOWN"} or strength == "WEAK":
            if arm != "DISARMED":
                transitions.append(f"{arm}->DISARMED:EVIDENCE_OR_SCORE_INVALID")
            arm = "DISARMED"
        elif arm == "DISARMED":
            transitions.append("DISARMED->PREARMED:BUILDING_OBSERVED")
            arm = "PREARMED"
        elif arm == "PREARMED" and strength in {"EARLY_CONFIRMED", "CLEAR", "STRONG"} and complete:
            transitions.append("PREARMED->ARMED:MINIMUM_EVIDENCE_PERSISTED")
            arm = "ARMED"
        elif arm == "ARMED" and not complete:
            transitions.append("ARMED->DISARMED:EVIDENCE_INVALID")
            arm = "DISARMED"
    state.arm = arm
    return tuple(transitions)


def _failure_notes(output: list[P3Diagnostic]) -> tuple[str, ...]:
    notes: list[str] = []
    if not any(c.strength != "WEAK" for c in output):
        notes.append("NO_BUILDING_DETECTED")
    if not any(c.strength in {"EARLY_CONFIRMED", "CLEAR", "STRONG"} for c in output):
        notes.append("NO_EARLY_CONFIRMATION_DETECTED")
    if not any(c.candidate.status == ENTRY_CANDIDATE for c in output):
        notes.append("NO_ENTRY_CANDIDATE_DETECTED")
    return tuple(notes)


@dataclass(frozen=True)
class P32Timeline:
    name: str
    flags: P32Flags
    checkpoints: tuple[P3Diagnostic, ...]
    first_building_ms: int | None
    first_early_confirmed_ms: int | None
    first_candidate_ms: int | None
    old_fast_probe_ms: int | None
    candidate_lead_minutes: float | None
    failure_notes: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        from dataclasses import asdict
        return {
            **asdict(self),
            "experiment_id": self.flags.experiment_id,
            "checkpoints": [c.to_dict() for c in self.checkpoints],
            "failure_notes": list(self.failure_notes),
        }
