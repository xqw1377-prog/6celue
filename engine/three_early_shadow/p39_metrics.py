"""P3.9 macro metrics — P3.8A timing, confirmation vs frozen Arm/Extension funnel."""
from __future__ import annotations

from statistics import median
from typing import Any, Callable

from engine.three_early_shadow.p3_diagnostic import ENTRY_CANDIDATE, P3Diagnostic
from engine.three_early_shadow.p37_versions import VersionSpec
from engine.three_early_shadow.p38a_timing import confirmation_lead_minutes
from engine.three_early_shadow.p39_strength import derive_strength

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


def _cp_at(checkpoints: tuple[P3Diagnostic, ...], ms: int | None) -> P3Diagnostic | None:
    if ms is None:
        return None
    return next((c for c in checkpoints if c.as_of_ms == ms), None)


def evaluate_macro(
    row: dict[str, Any],
    checkpoints: tuple[P3Diagnostic, ...],
    spec: VersionSpec,
    params: dict[str, Any],
    *,
    transform: Callable | None = None,
) -> dict[str, Any]:
    side = str(row["side"])
    breakout_ms = next((c.as_of_ms for c in checkpoints if c.operational_breakout == side), None)
    if breakout_ms is None:
        for c in checkpoints:
            if c.operational_breakout in {"UP", "DOWN"}:
                breakout_ms = c.as_of_ms
                break
    strengths = [derive_strength(cp, checkpoints, spec, params, transform=transform) for cp in checkpoints]
    by_ms = {cp.as_of_ms: strengths[i] for i, cp in enumerate(checkpoints)}
    building_ms = next((cp.as_of_ms for cp, s in zip(checkpoints, strengths) if s == "BUILDING"), None)
    early_ms = next((cp.as_of_ms for cp, s in zip(checkpoints, strengths) if s in CONFIRMED), None)
    armed_ms = next((cp.as_of_ms for cp in checkpoints if cp.arm_after in {"ARMED", "CONSUMED"}), None)
    consumed_ms = next((cp.as_of_ms for cp in checkpoints if cp.arm_after == "CONSUMED"), None)
    cand_ms = next(
        (cp.as_of_ms for cp in checkpoints if cp.candidate.status == ENTRY_CANDIDATE),
        None,
    )
    confirm_cp = _cp_at(checkpoints, early_ms)
    ext_floor = float(params.get("extension_candidate_score", 70.0))
    extension_high_at_confirm = bool(
        confirm_cp is not None and float(confirm_cp.extension.adjusted_score) >= ext_floor
    )
    arm_consumed_at_or_before_confirm = bool(
        early_ms is not None and consumed_ms is not None and consumed_ms <= early_ms
    )
    fresh_window = bool(
        early_ms is not None
        and not extension_high_at_confirm
        and not arm_consumed_at_or_before_confirm
    )
    mfe_ms = _mfe_proxy(checkpoints, side, breakout_ms)
    miss_at_breakout = bool(
        breakout_ms is not None and by_ms.get(breakout_ms, "") not in CONFIRMED
    )
    confirmed_after_move = bool(early_ms is not None and mfe_ms is not None and early_ms > mfe_ms)
    lead = confirmation_lead_minutes(breakout_ms, early_ms)
    return {
        "macro_regime_id": row["macro_regime_id"],
        "cell_id": spec.version_id,
        "side": side,
        "split": row.get("p39_split") or row.get("split"),
        "tercile": row.get("p39_tercile"),
        "direction_recognized": any(cp.side == side for cp in checkpoints),
        "building_lead_minutes": confirmation_lead_minutes(breakout_ms, building_ms),
        "confirmation_lead_minutes": lead,
        "miss_at_breakout": miss_at_breakout,
        "confirmed_after_move": confirmed_after_move,
        "confirmation": {
            "confirmed": early_ms is not None,
            "confirm_ms": early_ms,
            "building_ms": building_ms,
        },
        "frozen_funnel": {
            "armed": armed_ms is not None,
            "candidate": cand_ms is not None,
            "armed_ms": armed_ms,
            "candidate_ms": cand_ms,
            "consumed_ms": consumed_ms,
        },
        "fresh_candidate_window": fresh_window,
        "stale_at_confirm": {
            "extension_high": extension_high_at_confirm,
            "arm_consumed": arm_consumed_at_or_before_confirm,
            "frozen_candidate_already": bool(
                early_ms is not None and cand_ms is not None and cand_ms <= early_ms
            ),
        },
        "eligible_full": bool(row.get("eligible_for_full_candidate_evaluation")),
    }


def aggregate_rows(rows: list[dict[str, Any]]) -> dict[str, Any]:
    def _rate(vals: list) -> float | None:
        pool = [v for v in vals if v is not None]
        if not pool:
            return None
        return sum(1 for v in pool if v) / len(pool)

    out: dict[str, Any] = {"n_macros": len(rows), "by_side": {}}
    for side in ("UP", "DOWN"):
        pool = [r for r in rows if r["side"] == side]
        leads = [r["confirmation_lead_minutes"] for r in pool if r["confirmation_lead_minutes"] is not None]
        out["by_side"][side] = {
            "n": len(pool),
            "direction_recognition_rate": _rate([r["direction_recognized"] for r in pool]),
            "median_confirmation_lead_minutes": float(median(leads)) if leads else None,
            "n_with_confirm": len(leads),
            "miss_at_breakout_rate": _rate([r["miss_at_breakout"] for r in pool]),
            "confirmed_after_move_rate": _rate([r["confirmed_after_move"] for r in pool]),
            "confirmation_rate": _rate([r["confirmation"]["confirmed"] for r in pool]),
            "fresh_candidate_window_rate": _rate([r["fresh_candidate_window"] for r in pool]),
            "stale_extension_high_rate": _rate([r["stale_at_confirm"]["extension_high"] for r in pool]),
            "stale_arm_consumed_rate": _rate([r["stale_at_confirm"]["arm_consumed"] for r in pool]),
            "frozen_funnel_armed_rate": _rate([r["frozen_funnel"]["armed"] for r in pool]),
            "frozen_funnel_candidate_rate": _rate([r["frozen_funnel"]["candidate"] for r in pool]),
        }
    return out


def negative_false_confirm_rate(
    cluster_rows: list[dict[str, Any]],
    checkpoints_by_cluster: dict[str, tuple[P3Diagnostic, ...]],
    spec: VersionSpec,
    params: dict[str, Any],
    *,
    transform: Callable | None = None,
) -> dict[str, Any]:
    by_label: dict[str, dict[str, int]] = {}
    total = 0
    false_conf = 0
    for row in cluster_rows:
        cps = checkpoints_by_cluster.get(row["cluster_id"], ())
        if not cps:
            continue
        total += 1
        strengths = [derive_strength(cp, cps, spec, params, transform=transform) for cp in cps]
        hit = any(s in CONFIRMED for s in strengths)
        if hit:
            false_conf += 1
        lab = str(row.get("label") or "UNKNOWN")
        bucket = by_label.setdefault(lab, {"n": 0, "false_confirm": 0})
        bucket["n"] += 1
        bucket["false_confirm"] += int(hit)
    rates = {
        lab: (b["false_confirm"] / b["n"] if b["n"] else None)
        for lab, b in sorted(by_label.items())
    }
    return {
        "negative_clusters_evaluated": total,
        "false_confirmation_rate": false_conf / total if total else None,
        "by_label": by_label,
        "by_label_rate": rates,
    }
