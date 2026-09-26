"""P3.7 preregistered macro-level strength/persistence metrics."""
from __future__ import annotations

from statistics import median
from typing import Any

from engine.three_early_shadow.p3_diagnostic import ENTRY_CANDIDATE, P3Diagnostic
from engine.three_early_shadow.p37_versions import VersionSpec, derive_strength

MS_PER_MIN = 60 * 1000
CONFIRMED = frozenset({"EARLY_CONFIRMED", "CLEAR", "STRONG"})


def _mfe_proxy(checkpoints: tuple[P3Diagnostic, ...], side: str, breakout_ms: int | None) -> int | None:
    if not breakout_ms:
        return None
    scores = []
    for cp in checkpoints:
        if cp.as_of_ms < breakout_ms:
            continue
        s = cp.build_down.score if side == "DOWN" else cp.build_up.score
        scores.append((cp.as_of_ms, s))
    if not scores:
        return None
    return max(scores, key=lambda x: x[1])[0]


def evaluate_macro(
    row: dict[str, Any],
    checkpoints: tuple[P3Diagnostic, ...],
    spec: VersionSpec,
    params: dict[str, Any],
) -> dict[str, Any]:
    side = str(row["side"])
    breakout_ms = next(
        (c.as_of_ms for c in checkpoints if c.operational_breakout == side),
        None,
    )
    if breakout_ms is None:
        for c in checkpoints:
            if c.operational_breakout in {"UP", "DOWN"}:
                breakout_ms = c.as_of_ms
                break
    strengths = [derive_strength(cp, checkpoints, spec, params) for cp in checkpoints]
    by_ms = {cp.as_of_ms: (cp, strengths[i]) for i, cp in enumerate(checkpoints)}
    building_ms = next((cp.as_of_ms for cp, s in zip(checkpoints, strengths) if s == "BUILDING"), None)
    early_ms = next((cp.as_of_ms for cp, s in zip(checkpoints, strengths) if s in CONFIRMED), None)
    armed_ms = next((cp.as_of_ms for cp in checkpoints if cp.arm_after in {"ARMED", "CONSUMED"}), None)
    cand_ms = next(
        (cp.as_of_ms for cp in checkpoints if cp.candidate.status == ENTRY_CANDIDATE),
        None,
    )
    mfe_ms = _mfe_proxy(checkpoints, side, breakout_ms)
    flips = sum(
        1 for i in range(1, len(checkpoints))
        if checkpoints[i].side != checkpoints[i - 1].side
        and checkpoints[i].side in {"UP", "DOWN"}
        and checkpoints[i - 1].side in {"UP", "DOWN"}
    )
    miss_at_breakout = bool(
        breakout_ms is not None
        and by_ms.get(breakout_ms, (None, ""))[1] not in CONFIRMED
    )
    confirmed_after_move = bool(
        early_ms is not None and mfe_ms is not None and early_ms > mfe_ms
    )
    direction_ok = any(cp.side == side for cp in checkpoints)
    return {
        "macro_regime_id": row["macro_regime_id"],
        "version": spec.version_id,
        "side": side,
        "split": row.get("split"),
        "direction_recognized": direction_ok,
        "building_lead_minutes": (
            (building_ms - breakout_ms) / MS_PER_MIN if building_ms and breakout_ms else None
        ),
        "early_confirmed_lead_minutes": (
            (early_ms - breakout_ms) / MS_PER_MIN if early_ms and breakout_ms else None
        ),
        "miss_at_breakout": miss_at_breakout,
        "confirmed_after_move": confirmed_after_move,
        "flip_count": flips,
        "funnel": {
            "building": building_ms is not None,
            "early_confirmed": early_ms is not None,
            "armed": armed_ms is not None,
            "candidate": cand_ms is not None,
        },
        "eligible_strength": row.get("eligible_for_strength_calibration", False),
        "eligible_full": row.get("eligible_for_full_candidate_evaluation", False),
    }


def aggregate_version_metrics(rows: list[dict[str, Any]]) -> dict[str, Any]:
    def _side(side: str) -> list[dict]:
        return [r for r in rows if r["side"] == side]

    def _rate(vals: list[bool | None]) -> float | None:
        pool = [v for v in vals if v is not None]
        if not pool:
            return None
        return sum(1 for v in pool if v) / len(pool)

    out: dict[str, Any] = {"n_macros": len(rows), "by_side": {}}
    for side in ("UP", "DOWN"):
        pool = _side(side)
        leads = [r["early_confirmed_lead_minutes"] for r in pool if r["early_confirmed_lead_minutes"] is not None]
        out["by_side"][side] = {
            "n": len(pool),
            "direction_recognition_rate": _rate([r["direction_recognized"] for r in pool]),
            "median_early_confirmed_lead_minutes": float(median(leads)) if leads else None,
            "miss_at_breakout_rate": _rate([r["miss_at_breakout"] for r in pool]),
            "confirmed_after_move_rate": _rate([r["confirmed_after_move"] for r in pool]),
            "median_flip_count": float(median([r["flip_count"] for r in pool])) if pool else None,
            "funnel_early_confirmed_rate": _rate([r["funnel"]["early_confirmed"] for r in pool]),
            "funnel_armed_rate": _rate([r["funnel"]["armed"] for r in pool]),
            "funnel_candidate_rate": _rate([r["funnel"]["candidate"] for r in pool]),
        }
    out["late_confirmation_penalty"] = _rate([r["confirmed_after_move"] for r in rows])
    return out


def negative_control_metrics(
    events: list,
    checkpoints_by_event: dict[str, tuple[P3Diagnostic, ...]],
    spec: VersionSpec,
    params: dict[str, Any],
) -> dict[str, Any]:
    from engine.three_early_shadow.p36_schema import CanonicalEvent

    neg = [e for e in events if e.event_label in {"FALSE_BREAK", "CHOP", "SIPHON", "UNTRIGGERED"}]
    false_conf = 0
    total = 0
    for ev in neg:
        cps = checkpoints_by_event.get(ev.event_id, ())
        if not cps:
            continue
        total += 1
        strengths = [derive_strength(cp, cps, spec, params) for cp in cps]
        if any(s in CONFIRMED for s in strengths):
            false_conf += 1
    return {
        "negative_events_evaluated": total,
        "false_confirmation_rate": false_conf / total if total else None,
    }
