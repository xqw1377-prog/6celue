"""P3.9 selection — isolated comparisons only; no post-validation retune."""
from __future__ import annotations

from typing import Any

from engine.three_early_shadow.p39_cells import (
    BASELINE_PERSISTENCE_CELL,
    BASELINE_STRENGTH_CELL,
    persistence_isolation_cells,
    strength_isolation_cells,
)

SIDES = ("UP", "DOWN")


def _side(metrics: dict[str, Any], side: str) -> dict[str, Any]:
    return (metrics.get("by_side") or {}).get(side) or {}


def _lead(metrics: dict[str, Any], side: str) -> float | None:
    return _side(metrics, side).get("median_confirmation_lead_minutes")


def _rate(metrics: dict[str, Any], side: str, key: str) -> float | None:
    return _side(metrics, side).get(key)


def _n(metrics: dict[str, Any], side: str) -> int:
    return int(_side(metrics, side).get("n") or 0)


def _better_lead(cand: float | None, base: float | None) -> bool:
    if cand is None or base is None:
        return False
    return float(cand) > float(base)


def _not_worse_rate(cand: float | None, base: float | None) -> bool:
    if cand is None or base is None:
        return False
    return float(cand) <= float(base) + 1e-12


def isolated_verdict(
    *,
    cell_id: str,
    val: dict[str, Any],
    train: dict[str, Any],
    baseline_val: dict[str, Any],
    baseline_train: dict[str, Any],
    false_confirm: float | None,
    baseline_false_confirm: float | None,
    jackknife_stable: bool,
    tercile_ok: dict[str, bool],
    rule: dict[str, Any],
) -> dict[str, Any]:
    min_n = int(rule.get("min_val_n_per_side", 3))
    slack = float(rule.get("false_confirm_delta_max", 0.05))
    reasons: list[str] = []
    for side in SIDES:
        if _n(val, side) < min_n:
            reasons.append(f"{side}_val_n_below_{min_n}")
        if not _better_lead(_lead(val, side), _lead(baseline_val, side)):
            reasons.append(f"{side}_val_lead_not_earlier")
        if not _not_worse_rate(
            _rate(val, side, "miss_at_breakout_rate"),
            _rate(baseline_val, side, "miss_at_breakout_rate"),
        ):
            reasons.append(f"{side}_val_miss_worse")
        if not _not_worse_rate(
            _rate(val, side, "confirmed_after_move_rate"),
            _rate(baseline_val, side, "confirmed_after_move_rate"),
        ):
            reasons.append(f"{side}_val_late_move_worse")
        if rule.get("require_train_sign_agreement"):
            if not _better_lead(_lead(train, side), _lead(baseline_train, side)):
                reasons.append(f"{side}_train_lead_sign_disagree")
    if false_confirm is None or baseline_false_confirm is None:
        reasons.append("false_confirm_unevaluated")
    elif float(false_confirm) - float(baseline_false_confirm) > slack:
        reasons.append("false_confirm_increase_exceeds_slack")
    if rule.get("require_jackknife_stable") and not jackknife_stable:
        reasons.append("jackknife_unstable")
    for side in SIDES:
        if not tercile_ok.get(side):
            reasons.append(f"{side}_tercile_unstable")
    passed = not reasons
    return {
        "cell_id": cell_id,
        "pass": passed,
        "blockers": reasons,
        "val_lead": {s: _lead(val, s) for s in SIDES},
        "baseline_val_lead": {s: _lead(baseline_val, s) for s in SIDES},
        "false_confirm": false_confirm,
        "baseline_false_confirm": baseline_false_confirm,
    }


def jackknife_both_sides_earlier(
    cell_rows: list[dict[str, Any]],
    baseline_rows: list[dict[str, Any]],
    *,
    split_key: str = "DEV_VAL_P39",
) -> bool:
    from engine.three_early_shadow.p39_metrics import aggregate_rows

    ids = [r["macro_regime_id"] for r in cell_rows if r.get("split") == split_key]
    if len(ids) < 4:
        return False
    for drop in ids:
        c = aggregate_rows([r for r in cell_rows if r.get("split") == split_key and r["macro_regime_id"] != drop])
        b = aggregate_rows([r for r in baseline_rows if r.get("split") == split_key and r["macro_regime_id"] != drop])
        for side in SIDES:
            if not _better_lead(_lead(c, side), _lead(b, side)):
                return False
    return True


def tercile_ok(
    cell_rows: list[dict[str, Any]],
    baseline_rows: list[dict[str, Any]],
    *,
    min_terciles: int = 2,
) -> dict[str, bool]:
    from engine.three_early_shadow.p39_metrics import aggregate_rows

    out: dict[str, bool] = {}
    for side in SIDES:
        wins = 0
        for t in (1, 2, 3):
            c = aggregate_rows([r for r in cell_rows if r.get("tercile") == t and r["side"] == side])
            b = aggregate_rows([r for r in baseline_rows if r.get("tercile") == t and r["side"] == side])
            if _better_lead(_lead(c, side), _lead(b, side)):
                wins += 1
        out[side] = wins >= min_terciles
    return out


def select_isolated(
    *,
    val_by_cell: dict[str, dict[str, Any]],
    train_by_cell: dict[str, dict[str, Any]],
    false_by_cell: dict[str, dict[str, Any]],
    rows_by_cell: dict[str, list[dict[str, Any]]],
    rule: dict[str, Any],
) -> dict[str, Any]:
    strength_reports = []
    persist_reports = []
    min_terciles = int(rule.get("min_terciles_with_lead_improvement_per_side", 2))

    def _pack(cid: str, baseline_id: str) -> dict[str, Any]:
        jk = jackknife_both_sides_earlier(rows_by_cell[cid], rows_by_cell[baseline_id])
        terc = tercile_ok(rows_by_cell[cid], rows_by_cell[baseline_id], min_terciles=min_terciles)
        fc = (false_by_cell.get(cid) or {}).get("false_confirmation_rate")
        bf = (false_by_cell.get(baseline_id) or {}).get("false_confirmation_rate")
        return isolated_verdict(
            cell_id=cid,
            val=val_by_cell[cid],
            train=train_by_cell[cid],
            baseline_val=val_by_cell[baseline_id],
            baseline_train=train_by_cell[baseline_id],
            false_confirm=fc,
            baseline_false_confirm=bf,
            jackknife_stable=jk,
            tercile_ok=terc,
            rule=rule,
        )

    for cid in strength_isolation_cells():
        if cid == BASELINE_STRENGTH_CELL:
            continue
        strength_reports.append(_pack(cid, BASELINE_STRENGTH_CELL))
    for cid in persistence_isolation_cells():
        if cid == BASELINE_PERSISTENCE_CELL:
            continue
        persist_reports.append(_pack(cid, BASELINE_PERSISTENCE_CELL))

    strength_pass = [r for r in strength_reports if r["pass"]]
    persist_pass = [r for r in persist_reports if r["pass"]]
    if len(strength_pass) == 1:
        strength_decision = {"decision": "SELECTED", "selected": strength_pass[0]["cell_id"]}
    else:
        strength_decision = {
            "decision": "CONTINUE_RESEARCH",
            "selected": None,
            "reason": "no unique isolated strength winner on both sides without extra false confirms",
        }
    if len(persist_pass) == 1:
        persist_decision = {"decision": "SELECTED", "selected": persist_pass[0]["cell_id"]}
    else:
        persist_decision = {
            "decision": "CONTINUE_RESEARCH",
            "selected": None,
            "reason": "no unique isolated persistence winner; duration rule stays at P_CKPT unless later frozen",
        }
    return {
        "strength_isolation": {"baseline": BASELINE_STRENGTH_CELL, "reports": strength_reports, **strength_decision},
        "persistence_isolation": {
            "baseline": BASELINE_PERSISTENCE_CELL, "reports": persist_reports, **persist_decision,
        },
        "combination_cells_not_used_for_selection": True,
        "if_no_stable_winner": "CONTINUE_RESEARCH_KEEP_UNFROZEN",
    }
