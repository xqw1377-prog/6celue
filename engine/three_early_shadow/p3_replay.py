"""Deterministic P3 timeline runner over frozen diagnostic fixtures."""
from __future__ import annotations

import gzip
import hashlib
import json
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path
from statistics import median
from typing import Any, Iterable

from engine.three_early_shadow.p2_replay import load_market_dataset
from engine.three_early_shadow.pressure import pressure_snapshot
from engine.three_early_shadow.p3_diagnostic import (
    ENTRY_CANDIDATE,
    EXECUTION_NOT_EVALUATED,
    NO_CANDIDATE,
    BuildSide,
    CandidateDiagnostic,
    CrossMarketBar,
    P3Diagnostic,
    aggregate_complete,
    make_shadow_intent_id,
    raw_diagnostic,
    score_velocity,
)

ROOT = Path(__file__).resolve().parents[2]
FIXTURE_DIR = ROOT / "tests" / "fixtures" / "three_early"
PREREG_PATH = FIXTURE_DIR / "p3_diagnostic_preregistration.json"
CROSS_DATASET = FIXTURE_DIR / "p3_cross_market_20260907_11.jsonl.gz"
CROSS_MANIFEST = FIXTURE_DIR / "p3_cross_market_20260907_11_manifest.json"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def parse_utc_ms(value: str) -> int:
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return int(parsed.timestamp() * 1000)


def load_preregistration(path: Path | None = None) -> dict[str, Any]:
    target = Path(path) if path is not None else PREREG_PATH
    return json.loads(target.read_text(encoding="utf-8"))


def load_cross_market(
    path: Path | None = None,
    *,
    manifest_path: Path | None = None,
) -> tuple[CrossMarketBar, ...]:
    target = Path(path) if path is not None else CROSS_DATASET
    mp = Path(manifest_path) if manifest_path is not None else CROSS_MANIFEST
    manifest = json.loads(mp.read_text(encoding="utf-8"))
    if sha256_file(target) != str(manifest.get("dataset_sha256") or ""):
        raise ValueError("P3 cross-market fixture hash mismatch")
    rows: list[CrossMarketBar] = []
    with gzip.open(target, "rt", encoding="utf-8") as stream:
        for line in stream:
            if line.strip():
                rows.append(CrossMarketBar.from_dict(json.loads(line)))
    if len(rows) != int(manifest.get("row_count") or -1):
        raise ValueError("P3 cross-market fixture row count mismatch")
    return tuple(rows)


def group_cross_market(rows: Iterable[CrossMarketBar]) -> dict[str, tuple[CrossMarketBar, ...]]:
    groups: dict[str, list[CrossMarketBar]] = {}
    for row in rows:
        groups.setdefault(row.symbol, []).append(row)
    return {
        symbol: tuple(sorted(items, key=lambda item: (item.arrival_time_ms, item.open_time_ms)))
        for symbol, items in groups.items()
    }


@dataclass(frozen=True)
class P3Timeline:
    name: str
    start_ms: int
    end_ms: int
    checkpoints: tuple[P3Diagnostic, ...]
    first_building_ms: int | None
    first_early_confirmed_ms: int | None
    first_candidate_ms: int | None
    old_fast_probe_ms: int | None
    candidate_lead_minutes: float | None
    failure_notes: tuple[str, ...]

    def to_dict(self) -> dict[str, Any]:
        return {
            **asdict(self),
            "checkpoints": [item.to_dict() for item in self.checkpoints],
            "failure_notes": list(self.failure_notes),
        }


def _strength(score: float, evidence_complete: bool, persistence: int, params: dict[str, Any]) -> str:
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


def _phase(
    *,
    as_of_ms: int,
    strength: str,
    breakout: str,
    side: str,
    breakout_state: tuple[str, int] | None,
    extension_score: float,
    evidence_count: int,
    btc15_ret: float,
    prior_phase: str,
    params: dict[str, Any],
) -> str:
    if strength == "WEAK":
        return "LATENT"
    if extension_score >= float(params["extension_candidate_score"]):
        return "EXTENDED"
    active_breakout = breakout == side or (breakout_state is not None and breakout_state[0] == side)
    if active_breakout:
        started = breakout_state[1] if breakout_state else as_of_ms
        age = max(0, (as_of_ms - started) // (15 * 60 * 1000))
        if age == 0:
            return "RELEASE"
        if (side == "DOWN" and btc15_ret > 0) or (side == "UP" and btc15_ret < 0):
            return "PULLBACK"
        if prior_phase == "PULLBACK" and evidence_count == 3:
            return "RELOAD"
        return "EXPANSION"
    return "TRIGGER_READY" if evidence_count >= 2 else "ACCUMULATING"


def run_timeline(
    *,
    name: str,
    checkpoints_ms: Iterable[int],
    old_fast_probe_ms: int | None = None,
    cross_rows: tuple[CrossMarketBar, ...] | None = None,
    pressure_rows: tuple | None = None,
    prereg: dict[str, Any] | None = None,
) -> P3Timeline:
    config = prereg or load_preregistration()
    params = dict(config["diagnostic_thresholds"])
    cross = cross_rows or load_cross_market()
    grouped = group_cross_market(cross)
    btc_pressure = pressure_rows or load_market_dataset()
    points = sorted(set(int(point) for point in checkpoints_ms))

    score_history: list[tuple[int, float, float]] = []
    evidence_streak = {"UP": 0, "DOWN": 0}
    arm = "DISARMED"
    breakout_state: tuple[str, int] | None = None
    prior_phase = "LATENT"
    output: list[P3Diagnostic] = []

    for as_of_ms in points:
        if (
            breakout_state is not None
            and as_of_ms - breakout_state[1]
            > int(params["fresh_breakout_checkpoints"]) * 15 * 60 * 1000
        ):
            breakout_state = None
        # Pressure algorithm only needs recent windows; slicing reduces replay cost
        # without changing its six-window diagnostic components.
        pressure_cut = tuple(
            row for row in btc_pressure
            if as_of_ms - 10 * 24 * 60 * 60 * 1000 <= row.arrival_time_ms <= as_of_ms
        )
        pressure = pressure_snapshot(
            pressure_cut,
            as_of_ms=as_of_ms,
            arrival_assumption_ms=int(config["data"]["assumed_arrival_delay_ms"]),
        )
        raw = raw_diagnostic(
            as_of_ms=as_of_ms,
            pressure=pressure,
            rows_by_symbol=grouped,
            params=params,
            previous_scores=score_history,
            prior_breakout=breakout_state,
        )
        current_scores = (float(raw["score_up"]), float(raw["score_down"]))
        fast = score_velocity(
            score_history, current_scores, as_of_ms=as_of_ms, horizon_ms=15 * 60 * 1000,
        )
        medium = score_velocity(
            score_history, current_scores, as_of_ms=as_of_ms, horizon_ms=60 * 60 * 1000,
        )
        slow = score_velocity(
            score_history, current_scores, as_of_ms=as_of_ms, horizon_ms=4 * 60 * 60 * 1000,
        )
        score_history.append((as_of_ms, current_scores[0], current_scores[1]))

        side = str(raw["side"])
        side_evidence = [item for item in raw["evidence"] if item.side == side]
        evidence_count = sum(item.passed for item in side_evidence)
        complete = side in {"UP", "DOWN"} and evidence_count == 3
        if side in evidence_streak:
            evidence_streak[side] = evidence_streak[side] + 1 if complete else 0
            other = "DOWN" if side == "UP" else "UP"
            evidence_streak[other] = 0
        persistence = evidence_streak.get(side, 0)
        selected_score = current_scores[0] if side == "UP" else current_scores[1] if side == "DOWN" else 0.0
        strength = _strength(selected_score, complete, persistence, params)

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
            evidence_count=evidence_count,
            btc15_ret=float(raw["btc15_ret"]),
            prior_phase=prior_phase,
            params=params,
        )

        arm_before = arm
        arm_transitions: list[str] = []
        if arm in {"DISARMED", "PREARMED", "ARMED"}:
            if side not in {"UP", "DOWN"} or strength == "WEAK":
                if arm != "DISARMED":
                    arm_transitions.append(f"{arm}->DISARMED:EVIDENCE_OR_SCORE_INVALID")
                arm = "DISARMED"
            elif arm == "DISARMED":
                arm_transitions.append("DISARMED->PREARMED:BUILDING_OBSERVED")
                arm = "PREARMED"
            elif arm == "PREARMED" and strength in {"EARLY_CONFIRMED", "CLEAR", "STRONG"} and complete:
                arm_transitions.append("PREARMED->ARMED:MINIMUM_EVIDENCE_PERSISTED")
                arm = "ARMED"
            elif arm == "ARMED" and not complete:
                arm_transitions.append("ARMED->DISARMED:EVIDENCE_INVALID")
                arm = "DISARMED"

        blockers: list[str] = []
        if not complete:
            blockers.append("MINIMUM_EVIDENCE_INCOMPLETE")
        if float(raw["extension"].adjusted_score) >= float(params["extension_candidate_score"]):
            blockers.append("EXTENSION_HIGH")
        if arm == "CONSUMED":
            blockers.append("ARM_CONSUMED")
        if arm != "ARMED":
            blockers.append("ARM_NOT_ARMED")

        action = ""
        invalidation = raw["support"] if side == "UP" else raw["resistance"] if side == "DOWN" else None
        if not blockers and invalidation is not None:
            if phase == "RELOAD":
                action = "RELOAD_ENTRY"
            elif strength == "EARLY_CONFIRMED":
                action = "EARLY_ENTRY"
            elif strength in {"CLEAR", "STRONG"} and phase in {"RELEASE", "EXPANSION"}:
                action = "NORMAL_ENTRY"
        # A diagnostic PROBE may use two independent families, but never bypass
        # missing structure/invalidation or an unarmed Arm.
        if (
            not action
            and arm == "ARMED"
            and evidence_count >= 2
            and invalidation is not None
            and "EXTENSION_HIGH" not in blockers
            and strength == "BUILDING"
        ):
            action = "PROBE"
            blockers = [item for item in blockers if item not in {"MINIMUM_EVIDENCE_INCOMPLETE"}]

        shadow_intent = ""
        status = NO_CANDIDATE
        if action:
            shadow_intent = make_shadow_intent_id(
                as_of_ms=as_of_ms, side=side, action=action, invalidation=invalidation,
            )
            status = ENTRY_CANDIDATE
            # Only this model's own candidate consumes its shadow Arm.
            arm_transitions.append("ARMED->CONSUMED:SHADOW_CANDIDATE_EMITTED")
            arm = "CONSUMED"
            blockers = []

        candidate = CandidateDiagnostic(
            status=status,
            candidate_action=action,
            candidate_time_ms=as_of_ms if action else 0,
            invalidation_level=float(invalidation) if invalidation is not None else None,
            shadow_intent_id=shadow_intent,
            execution_order_id="",
            execution_status=EXECUTION_NOT_EVALUATED,
            block_reasons=tuple(dict.fromkeys(blockers)),
        )
        diagnostic = P3Diagnostic(
            as_of_ms=as_of_ms,
            build_up=BuildSide(
                "UP", round(current_scores[0], 6), round(fast[0], 6),
                round(medium[0], 6), round(slow[0], 6),
                {key: round(value, 8) for key, value in raw["components_up"].items()},
            ),
            build_down=BuildSide(
                "DOWN", round(current_scores[1], 6), round(fast[1], 6),
                round(medium[1], 6), round(slow[1], 6),
                {key: round(value, 8) for key, value in raw["components_down"].items()},
            ),
            side=side,
            strength=strength,
            phase=phase,
            extension=raw["extension"],
            evidence=tuple(raw["evidence"]),
            evidence_complete=complete,
            evidence_persistence=persistence,
            arm_before=arm_before,
            arm_after=arm,
            arm_transitions=tuple(arm_transitions),
            candidate=candidate,
            registered_support=float(raw["support"]) if raw["support"] is not None else None,
            registered_resistance=float(raw["resistance"]) if raw["resistance"] is not None else None,
            operational_breakout=str(raw["breakout"]),
            input_hash=str(raw["input_hash"]),
        )
        output.append(diagnostic)
        prior_phase = phase

    first_building = next((item.as_of_ms for item in output if item.strength != "WEAK"), None)
    first_early = next((
        item.as_of_ms for item in output
        if item.strength in {"EARLY_CONFIRMED", "CLEAR", "STRONG"}
    ), None)
    first_candidate = next((
        item.as_of_ms for item in output if item.candidate.status == ENTRY_CANDIDATE
    ), None)
    lead = None
    if first_candidate is not None and old_fast_probe_ms is not None:
        lead = round((old_fast_probe_ms - first_candidate) / 60000.0, 3)
    failures: list[str] = []
    if first_building is None:
        failures.append("NO_BUILDING_DETECTED")
    if first_early is None:
        failures.append("NO_EARLY_CONFIRMATION_DETECTED")
    if first_candidate is None:
        failures.append("NO_ENTRY_CANDIDATE_DETECTED")
    return P3Timeline(
        name=name,
        start_ms=points[0] if points else 0,
        end_ms=points[-1] if points else 0,
        checkpoints=tuple(output),
        first_building_ms=first_building,
        first_early_confirmed_ms=first_early,
        first_candidate_ms=first_candidate,
        old_fast_probe_ms=old_fast_probe_ms,
        candidate_lead_minutes=lead,
        failure_notes=tuple(failures),
    )


def find_false_break_case(
    cross_rows: tuple[CrossMarketBar, ...],
    *,
    params: dict[str, Any],
) -> dict[str, Any] | None:
    """Evaluation-only selector frozen in preregistration.

    Runtime breakout uses only prior bars. Looking forward up to 60 minutes is
    used solely to label whether that historical breakout was reclaimed.
    """
    btc = [row for row in cross_rows if row.symbol == "BTCUSDT"]
    end_ms = max((row.arrival_time_ms for row in btc), default=0)
    bars = aggregate_complete(btc, as_of_ms=end_ms, width_ms=15 * 60 * 1000)
    reclaim_n = int(params["false_break_reclaim_minutes"]) // 15
    for idx in range(17, len(bars) - reclaim_n):
        history = bars[idx - 16:idx]
        current = bars[idx]
        ranges = [max(bar.high - bar.low, abs(bar.close - bar.open)) for bar in bars[max(0, idx - 32):idx]]
        atr = max(median(ranges) * float(params["effective_atr_median_floor"]), 1e-9)
        support = min(bar.low for bar in history)
        resistance = max(bar.high for bar in history)
        if current.close < support - float(params["operational_breakout_atr"]) * atr:
            future = bars[idx + 1: idx + 1 + reclaim_n]
            reclaimed = next((bar for bar in future if bar.close > support), None)
            if reclaimed:
                return {
                    "side": "DOWN",
                    "breakout_ms": current.end_ms,
                    "registered_level": support,
                    "reclaim_ms": reclaimed.end_ms,
                    "selection_role": "EVALUATION_LABEL_ONLY",
                }
        if current.close > resistance + float(params["operational_breakout_atr"]) * atr:
            future = bars[idx + 1: idx + 1 + reclaim_n]
            reclaimed = next((bar for bar in future if bar.close < resistance), None)
            if reclaimed:
                return {
                    "side": "UP",
                    "breakout_ms": current.end_ms,
                    "registered_level": resistance,
                    "reclaim_ms": reclaimed.end_ms,
                    "selection_role": "EVALUATION_LABEL_ONLY",
                }
    return None


def checkpoint_range(start_ms: int, end_ms: int, step_minutes: int = 15) -> list[int]:
    step = int(step_minutes) * 60 * 1000
    return list(range(int(start_ms), int(end_ms) + 1, step))
