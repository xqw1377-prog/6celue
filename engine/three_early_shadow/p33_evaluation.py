"""P3.3 evaluation metrics across experiments and scenarios."""
from __future__ import annotations

from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Any, Iterable

from engine.three_early_shadow.p3_diagnostic import ENTRY_CANDIDATE
from engine.three_early_shadow.p3_replay import checkpoint_range, parse_utc_ms, run_timeline
from engine.three_early_shadow.p32_replay import P32Flags, run_timeline_p32
from engine.three_early_shadow.p33_extension_origin import diagnose_position


@dataclass(frozen=True)
class MetricResult:
    value: Any
    status: str
    detail: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


@dataclass(frozen=True)
class ExperimentScenarioEval:
    experiment_id: str
    scenario_id: str
    scenario_type: str
    side: str
    new_candidates: list[dict[str, Any]]
    false_candidates: MetricResult
    missed_valid_trends: MetricResult
    opportunity_loss_after_block: MetricResult
    duplicate_candidates: int
    direction_only: bool

    def to_dict(self) -> dict[str, Any]:
        return {
            "experiment_id": self.experiment_id,
            "scenario_id": self.scenario_id,
            "scenario_type": self.scenario_type,
            "side": self.side,
            "new_candidates": self.new_candidates,
            "false_candidates": self.false_candidates.to_dict(),
            "missed_valid_trends": self.missed_valid_trends.to_dict(),
            "opportunity_loss_after_block": self.opportunity_loss_after_block.to_dict(),
            "duplicate_candidates": self.duplicate_candidates,
            "direction_only": self.direction_only,
        }


def _iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def _run_experiment(
    experiment_id: str,
    checkpoints: list[int],
    *,
    cross,
    pressure,
    prereg_p32,
    legacy_ms: int | None,
):
    if experiment_id == "P3_BASELINE":
        return run_timeline(
            name=experiment_id,
            checkpoints_ms=checkpoints,
            old_fast_probe_ms=legacy_ms,
            cross_rows=cross,
            pressure_rows=pressure,
        )
    flags = {
        "P32_ARM_ONLY": P32Flags.arm_only(),
        "P32_STRENGTH_ONLY": P32Flags.strength_only(),
        "P32_COMBINED": P32Flags.combined(),
    }[experiment_id]
    return run_timeline_p32(
        name=experiment_id,
        checkpoints_ms=checkpoints,
        flags=flags,
        old_fast_probe_ms=legacy_ms,
        cross_rows=cross,
        pressure_rows=pressure,
        prereg=prereg_p32,
    )


def _btc_path(rows, start_ms: int, end_ms: int) -> list[tuple[int, float]]:
    out = []
    for r in rows:
        if start_ms <= r.arrival_time_ms <= end_ms:
            out.append((r.arrival_time_ms, r.close))
    return out


def _max_favorable_adverse(
    path: list[tuple[int, float]],
    *,
    start_ms: int,
    horizon_ms: int,
    side: str,
    entry_price: float,
) -> tuple[float | None, float | None]:
    end = start_ms + horizon_ms
    window = [(t, p) for t, p in path if start_ms <= t <= end]
    if not window or entry_price <= 0:
        return None, None
    if side == "DOWN":
        fav = max((entry_price - p) / entry_price for _, p in window)
        adv = max((p - entry_price) / entry_price for _, p in window)
    elif side == "UP":
        fav = max((p - entry_price) / entry_price for _, p in window)
        adv = max((entry_price - p) / entry_price for _, p in window)
    else:
        return None, None
    return fav, adv


def evaluate_false_candidates(
    candidates: list[dict],
    *,
    btc_rows,
    side: str,
    horizon_ms: int,
    false_thresh: float = 0.003,
    fav_thresh: float = 0.005,
) -> MetricResult:
    if not candidates:
        return MetricResult(0, "NOT_EVALUATED", "no candidates to evaluate")
    if side not in {"UP", "DOWN"}:
        return MetricResult(None, "NOT_EVALUATED", "no directional side")
    path = _btc_path(btc_rows, 0, 10**15)
    false_ids = []
    for cand in candidates:
        fav, adv = _max_favorable_adverse(
            path, start_ms=cand["as_of_ms"], horizon_ms=horizon_ms, side=side, entry_price=cand.get("price", 0),
        )
        if fav is None:
            continue
        if adv >= false_thresh and (fav < fav_thresh or adv > fav):
            false_ids.append(cand["shadow_intent_id"])
    return MetricResult(
        len(false_ids),
        "EVALUATED",
        f"false_ids={false_ids}" if false_ids else "none flagged within horizon",
    )


def evaluate_missed_trend(
    scenario: dict,
    candidates: list[dict],
    *,
    btc_rows,
    horizon_ms: int,
) -> MetricResult:
    if scenario["type"] != "TRUE_TREND":
        return MetricResult(None, "NOT_EVALUATED", "scenario not TRUE_TREND")
    side = scenario["side"]
    if side not in {"UP", "DOWN"}:
        return MetricResult(None, "NOT_EVALUATED", "no directional label")
    ref = scenario.get("legacy_reference_ms")
    start = parse_utc_ms(scenario["start_utc"])
    end = parse_utc_ms(scenario["end_utc"])
    path = _btc_path(btc_rows, start, end + horizon_ms)
    if len(path) < 2:
        return MetricResult(None, "NOT_EVALUATED", "insufficient btc path")
    entry_price = path[0][1]
    fav, _ = _max_favorable_adverse(path, start_ms=start, horizon_ms=end - start + horizon_ms, side=side, entry_price=entry_price)
    if fav is None or fav < 0.008:
        return MetricResult(None, "NOT_EVALUATED", "trend move below evaluation threshold in window")
    deadline = ref or end
    had_early = any(c["as_of_ms"] <= deadline for c in candidates)
    if had_early:
        return MetricResult(0, "EVALUATED", "candidate present before reference")
    return MetricResult(1, "EVALUATED", f"no candidate before {_iso(deadline)}")


def evaluate_opportunity_loss(
    timeline,
    *,
    btc_rows,
    side: str,
    horizon_ms: int,
    loss_thresh: float = 0.005,
) -> MetricResult:
    if side not in {"UP", "DOWN"}:
        return MetricResult(None, "NOT_EVALUATED", "no directional side")
    blocked = []
    for cp in timeline.checkpoints:
        reasons = [r for r in cp.candidate.block_reasons if r not in {"ARM_CONSUMED"}]
        if reasons and cp.candidate.status != ENTRY_CANDIDATE:
            blocked.append((cp.as_of_ms, reasons, cp.candidate.invalidation_level or cp.build_down.score))
    if not blocked:
        return MetricResult(None, "NOT_EVALUATED", "no explicit block checkpoints")
    path = _btc_path(btc_rows, 0, 10**15)
    losses = []
    for ms, reasons, _ in blocked:
        price = next((p for t, p in reversed(path) if t <= ms), None)
        if price is None:
            continue
        fav, _ = _max_favorable_adverse(path, start_ms=ms, horizon_ms=horizon_ms, side=side, entry_price=price)
        if fav is not None and fav >= loss_thresh:
            losses.append({"as_of_ms": ms, "reasons": reasons, "favorable_move_pct": round(fav * 100, 4)})
    if not losses:
        return MetricResult(0, "EVALUATED", "blocks did not precede large favorable moves")
    return MetricResult(len(losses), "EVALUATED", f"loss_events={len(losses)}")


def evaluate_scenario(
    experiment_id: str,
    scenario: dict,
    *,
    cross,
    pressure,
    prereg_p32,
    prereg_p33,
    btc_rows,
) -> ExperimentScenarioEval:
    start = parse_utc_ms(scenario["start_utc"])
    end = parse_utc_ms(scenario["end_utc"])
    step = int(prereg_p32["windows"]["checkpoint_minutes"])
    points = checkpoint_range(start, end, step)
    legacy = scenario.get("legacy_reference_ms")
    if legacy:
        points.append(int(legacy))
    tl = _run_experiment(experiment_id, points, cross=cross, pressure=pressure, prereg_p32=prereg_p32, legacy_ms=legacy)
    horizon = int(prereg_p33["observation_horizons"]["candidate_outcome_ms"])
    block_horizon = int(prereg_p33["observation_horizons"]["block_outcome_ms"])
    cands = []
    for cp in tl.checkpoints:
        if cp.candidate.status == ENTRY_CANDIDATE:
            price = next(
                (r.close for r in btc_rows if r.symbol == "BTCUSDT" and r.arrival_time_ms <= cp.as_of_ms),
                None,
            )
            cands.append({
                "as_of_ms": cp.as_of_ms,
                "as_of_utc": _iso(cp.as_of_ms),
                "action": cp.candidate.candidate_action,
                "shadow_intent_id": cp.candidate.shadow_intent_id,
                "price": price,
                "side": cp.side,
            })
    dup = sum(1 for c in tl.checkpoints if "DUPLICATE_CANDIDATE_SUPPRESSED" in c.candidate.block_reasons)
    side = scenario["side"] if scenario["side"] in {"UP", "DOWN"} else "NONE"
    eval_side = side if side != "NONE" else next((c["side"] for c in cands), "NONE")
    false_m = evaluate_false_candidates(cands, btc_rows=btc_rows, side=eval_side, horizon_ms=horizon)
    missed_m = evaluate_missed_trend(scenario, cands, btc_rows=btc_rows, horizon_ms=horizon)
    loss_m = evaluate_opportunity_loss(tl, btc_rows=btc_rows, side=eval_side, horizon_ms=block_horizon)
    return ExperimentScenarioEval(
        experiment_id=experiment_id,
        scenario_id=scenario["id"],
        scenario_type=scenario["type"],
        side=side,
        new_candidates=cands,
        false_candidates=false_m,
        missed_valid_trends=missed_m,
        opportunity_loss_after_block=loss_m,
        duplicate_candidates=dup,
        direction_only=prereg_p33.get("symbol_selection_for_entry") == "NOT_IMPLEMENTED",
    )
