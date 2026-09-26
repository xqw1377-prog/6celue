"""P3.8A DOWN late confirmation — single primary cause + marginal delays."""
from __future__ import annotations

from typing import Any

from engine.three_early_shadow.p3_diagnostic import P3Diagnostic
from engine.three_early_shadow.p37_versions import VersionSpec, derive_strength, persistence_satisfied
from engine.three_early_shadow.p38a_timing import confirmation_lead_minutes

MS_PER_MIN = 60 * 1000
CONFIRMED = frozenset({"EARLY_CONFIRMED", "CLEAR", "STRONG"})
CHECKPOINT_MIN = 15
CADENCE_MAX_MARGINAL_MIN = CHECKPOINT_MIN


def _fam_first(checkpoints: tuple[P3Diagnostic, ...], side: str, family: str) -> int | None:
    for cp in checkpoints:
        for ev in cp.evidence:
            if ev.side == side and ev.family == family and ev.passed:
                return cp.as_of_ms
    return None


def _pressure_start(checkpoints: tuple[P3Diagnostic, ...], side: str, floor: float = 0.05) -> int | None:
    for cp in checkpoints:
        comp = cp.build_down.components if side == "DOWN" else cp.build_up.components
        if float(comp.get("daily_pressure", 0)) >= floor or float(comp.get("four_hour_pressure", 0)) >= floor:
            return cp.as_of_ms
    return None


def _mfe_time(checkpoints: tuple[P3Diagnostic, ...], side: str, breakout_ms: int | None) -> int | None:
    if not breakout_ms:
        return None
    best_t = None
    best_s = -1.0
    for cp in checkpoints:
        if cp.as_of_ms < breakout_ms:
            continue
        s = cp.build_down.score if side == "DOWN" else cp.build_up.score
        if s > best_s:
            best_s = s
            best_t = cp.as_of_ms
    return best_t


def _cadence_wait_minutes(three_ms: int | None, early_ms: int | None) -> float:
    if three_ms is None or early_ms is None or early_ms < three_ms:
        return 0.0
    raw = (early_ms - three_ms) / MS_PER_MIN
    return min(CADENCE_MAX_MARGINAL_MIN, max(0.0, raw))


def attribute_down_macro_p38a(
    macro_id: str,
    checkpoints: tuple[P3Diagnostic, ...],
    spec: VersionSpec,
    params: dict[str, Any],
    *,
    breakout_ms: int | None = None,
) -> dict[str, Any]:
    side = "DOWN"
    cps = [c for c in checkpoints if c.side in {"UP", "DOWN", "NONE"}]
    if not cps:
        return {"macro_regime_id": macro_id, "side": side, "status": "NO_CHECKPOINTS"}

    if breakout_ms is None:
        for cp in cps:
            if cp.operational_breakout == side:
                breakout_ms = cp.as_of_ms
                break

    strengths = [derive_strength(cp, tuple(cps), spec, params) for cp in cps]
    building_ms = next((cp.as_of_ms for cp, s in zip(cps, strengths) if s == "BUILDING"), None)
    early_ms = next((cp.as_of_ms for cp, s in zip(cps, strengths) if s in CONFIRMED), None)
    struct_ms = _fam_first(cps, side, "structure")
    prop_ms = _fam_first(cps, side, "propagation_hold")
    beh_ms = _fam_first(cps, side, "behavior")
    three_ms = max(t for t in (struct_ms, prop_ms, beh_ms) if t) if any((struct_ms, prop_ms, beh_ms)) else None
    persist_ms = next(
        (cp.as_of_ms for cp in cps if persistence_satisfied(cp, tuple(cps), spec)),
        None,
    )
    pressure_ms = _pressure_start(cps, side)
    mfe_ms = _mfe_time(cps, side, breakout_ms)

    timing = confirmation_lead_minutes(breakout_ms, early_ms)
    confirmed_after_move = bool(early_ms and mfe_ms and early_ms > mfe_ms)

    causes: list[dict[str, Any]] = []
    if breakout_ms and early_ms and early_ms > breakout_ms + 2 * CHECKPOINT_MIN * MS_PER_MIN:
        if pressure_ms and pressure_ms > breakout_ms + CHECKPOINT_MIN * MS_PER_MIN:
            causes.append({
                "cause": "PRESSURE_LATE",
                "event_ms": pressure_ms,
                "marginal_delay_minutes": round((pressure_ms - breakout_ms) / MS_PER_MIN, 2),
            })
        if struct_ms and struct_ms > breakout_ms + CHECKPOINT_MIN * MS_PER_MIN:
            causes.append({
                "cause": "STRUCTURE_LATE",
                "event_ms": struct_ms,
                "marginal_delay_minutes": round((struct_ms - breakout_ms) / MS_PER_MIN, 2),
            })
        if prop_ms and prop_ms > breakout_ms + CHECKPOINT_MIN * MS_PER_MIN:
            causes.append({
                "cause": "PROPAGATION_LATE",
                "event_ms": prop_ms,
                "marginal_delay_minutes": round((prop_ms - breakout_ms) / MS_PER_MIN, 2),
            })
        if beh_ms and beh_ms > breakout_ms + CHECKPOINT_MIN * MS_PER_MIN:
            causes.append({
                "cause": "BEHAVIOR_LATE",
                "event_ms": beh_ms,
                "marginal_delay_minutes": round((beh_ms - breakout_ms) / MS_PER_MIN, 2),
            })
        if three_ms and persist_ms and persist_ms > three_ms + CHECKPOINT_MIN * MS_PER_MIN:
            causes.append({
                "cause": "PERSISTENCE_LATE",
                "event_ms": persist_ms,
                "marginal_delay_minutes": round((persist_ms - three_ms) / MS_PER_MIN, 2),
            })
        cadence_marginal = _cadence_wait_minutes(three_ms, early_ms)
        if three_ms and early_ms and early_ms >= three_ms + CHECKPOINT_MIN * MS_PER_MIN:
            causes.append({
                "cause": "UPDATE_CADENCE_LATE",
                "event_ms": early_ms,
                "marginal_delay_minutes": cadence_marginal,
                "cadence_minutes": CHECKPOINT_MIN,
                "note": "marginal capped at one bar boundary",
            })
        if three_ms and persist_ms and early_ms and early_ms > persist_ms + CHECKPOINT_MIN * MS_PER_MIN:
            causes.append({
                "cause": "THRESHOLD_LATE",
                "event_ms": early_ms,
                "marginal_delay_minutes": round((early_ms - persist_ms) / MS_PER_MIN, 2),
            })
    if not causes and confirmed_after_move:
        causes.append({
            "cause": "THRESHOLD_LATE",
            "event_ms": early_ms,
            "marginal_delay_minutes": None,
        })

    causes.sort(key=lambda c: (c.get("event_ms") or 0, c["cause"]))
    primary = causes[0]["cause"] if causes else None
    contributing = [c["cause"] for c in causes[1:]] if len(causes) > 1 else []

    return {
        "macro_regime_id": macro_id,
        "side": side,
        "version": spec.version_id,
        "operational_breakout_ms": breakout_ms,
        "early_confirmed_ms": early_ms,
        "confirmation_lead_minutes": timing,
        "confirmed_after_move": confirmed_after_move,
        "primary_late_cause": primary,
        "contributing_late_causes": contributing,
        "late_cause_details": causes,
        "legacy_late_attribution_tags": sorted({c["cause"] for c in causes}),
        "checkpoint_cadence_minutes": CHECKPOINT_MIN,
    }
