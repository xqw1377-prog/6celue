"""P3.9 isolated strength/persistence comparison — no post-val retune."""
from __future__ import annotations

from engine.three_early_shadow.p38a_timing import confirmation_lead_minutes
from engine.three_early_shadow.p39_breadth_pool import POOL_NAME, pool_from_layers
from engine.three_early_shadow.p39_cells import (
    BASELINE_STRENGTH_CELL,
    LEGACY_V0,
    LEGACY_V1,
    LEGACY_V2,
    LEGACY_V3,
    build_grid,
    combination_report_cells,
    persistence_isolation_cells,
    strength_isolation_cells,
)
from engine.three_early_shadow.p39_selection import isolated_verdict
from engine.three_early_shadow.p39_split import SPLIT_TRAIN, SPLIT_VAL, assign_time_forward
from engine.three_early_shadow.p39_strength import ablate_core_from_breadth_propagation


def test_grid_maps_legacy_v0_v1_and_confounds_v2_v3():
    grid = build_grid(44.68)
    assert LEGACY_V0 == BASELINE_STRENGTH_CELL
    assert grid[LEGACY_V0].strength_axis == "composite_legacy"
    assert grid[LEGACY_V0].persistence_mode == "checkpoint_15m"
    assert grid[LEGACY_V1].strength_axis == "persistence_axis_legacy_70"
    assert grid[LEGACY_V1].persistence_mode == "checkpoint_15m"
    assert grid[LEGACY_V2].strength_axis == "persistence_axis_recalibrated"
    assert grid[LEGACY_V2].persistence_mode == "actual_minutes"
    assert grid[LEGACY_V3].persistence_mode == "htf_accumulation_short_confirm"
    assert LEGACY_V2 in combination_report_cells() or LEGACY_V2 == "S_PERSIST_CAL__P_MINUTES"
    assert "S_PERSIST_CAL__P_MINUTES" in combination_report_cells()
    assert "S_PERSIST_CAL__P_HTF" in combination_report_cells()
    assert set(strength_isolation_cells()) == {
        "S_COMPOSITE__P_CKPT", "S_PERSIST_70__P_CKPT", "S_PERSIST_CAL__P_CKPT",
    }
    assert set(persistence_isolation_cells()) == {
        "S_PERSIST_70__P_CKPT", "S_PERSIST_70__P_MINUTES", "S_PERSIST_70__P_HTF",
    }


def test_p38a_positive_lead_is_early():
    breakout = 1_000_000
    confirm = 1_000_000 - 45 * 60 * 1000
    assert confirmation_lead_minutes(breakout, confirm) == 45.0


def test_time_forward_is_ordered_not_hash():
    rows = [
        {"macro_regime_id": f"m{i}", "start_ms": 1000 + i * 100, "end_ms": 1050 + i * 100, "side": "UP"}
        for i in range(10)
    ]
    tagged = assign_time_forward(rows, train_fraction=0.70, purge_ms=10)
    trains = [r for r in tagged if r["p39_split"] == SPLIT_TRAIN]
    vals = [r for r in tagged if r["p39_split"] == SPLIT_VAL]
    assert trains
    assert max(r["end_ms"] for r in trains) <= min(r["start_ms"] for r in vals) if vals else True
    assert all(r["p39_split"] in {SPLIT_TRAIN, SPLIT_VAL, "PURGED_P39"} for r in tagged)


def test_ablation_removes_core_term_only():
    raw = {"breadth_propagation": 0.80, "core_confirmation": 1.0, "behavior": 0.5}
    out = ablate_core_from_breadth_propagation(raw)
    assert out["core_confirmation"] == 1.0
    assert abs(out["breadth_propagation"] - 0.65) < 1e-9


def test_data_eligible_pool_is_named_and_keeps_core():
    layers = {
        "BTCUSDT": {"data": {"available": True}, "execution": {"notional_usdt_15m_median": 9e9, "notional_gate_pass": True}},
        "ETHUSDT": {"data": {"available": True}, "execution": {"notional_usdt_15m_median": 8e6, "notional_gate_pass": True}},
        "SOLUSDT": {"data": {"available": True}, "execution": {"notional_usdt_15m_median": 6e6, "notional_gate_pass": True}},
        "BNBUSDT": {"data": {"available": True}, "execution": {"notional_usdt_15m_median": 2e6, "notional_gate_pass": False}},
        "XRPUSDT": {"data": {"available": True}, "execution": {"notional_usdt_15m_median": 1e6, "notional_gate_pass": False}},
    }
    pool = pool_from_layers(layers)
    assert pool["pool_name"] == POOL_NAME
    assert "BTCUSDT" not in pool["members"]
    assert pool["member_n"] == 4
    assert pool["core_share"] == 0.75
    assert "XRPUSDT" in pool["added_vs_old_notional_non_core"]


def test_isolated_verdict_requires_both_sides():
    def _m(up_lead, down_lead, miss=0.2, late=0.1, n=5):
        side = lambda lead: {
            "n": n,
            "median_confirmation_lead_minutes": lead,
            "miss_at_breakout_rate": miss,
            "confirmed_after_move_rate": late,
        }
        return {"by_side": {"UP": side(up_lead), "DOWN": side(down_lead)}}

    rule = {
        "min_val_n_per_side": 3,
        "false_confirm_delta_max": 0.05,
        "require_train_sign_agreement": True,
        "require_jackknife_stable": True,
    }
    both = isolated_verdict(
        cell_id="S_PERSIST_70__P_CKPT",
        val=_m(10, 8),
        train=_m(12, 6),
        baseline_val=_m(0, 0),
        baseline_train=_m(0, 0),
        false_confirm=0.20,
        baseline_false_confirm=0.18,
        jackknife_stable=True,
        tercile_ok={"UP": True, "DOWN": True},
        rule=rule,
    )
    assert both["pass"] is True
    down_fail = isolated_verdict(
        cell_id="S_PERSIST_70__P_CKPT",
        val=_m(10, -5),
        train=_m(12, 6),
        baseline_val=_m(0, 0),
        baseline_train=_m(0, 0),
        false_confirm=0.20,
        baseline_false_confirm=0.18,
        jackknife_stable=True,
        tercile_ok={"UP": True, "DOWN": True},
        rule=rule,
    )
    assert down_fail["pass"] is False
    assert "DOWN_val_lead_not_earlier" in down_fail["blockers"]
    extra_false = isolated_verdict(
        cell_id="S_PERSIST_70__P_CKPT",
        val=_m(10, 8),
        train=_m(12, 6),
        baseline_val=_m(0, 0),
        baseline_train=_m(0, 0),
        false_confirm=0.30,
        baseline_false_confirm=0.18,
        jackknife_stable=True,
        tercile_ok={"UP": True, "DOWN": True},
        rule=rule,
    )
    assert extra_false["pass"] is False
