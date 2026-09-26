"""P3.3 evaluation metrics and extension origin candidate model."""
from __future__ import annotations

import json
from pathlib import Path

from engine.three_early_shadow.p3_diagnostic import aggregate_complete
from engine.three_early_shadow.p3_replay import load_cross_market, group_cross_market
from engine.three_early_shadow.p32_replay import load_p32_preregistration
from engine.three_early_shadow.p33_extension_origin import build_origin_state_causal
from engine.three_early_shadow.p33_isolated_2054 import cold_start_diagnosis_2054, position_gate_diagnosis_2054

ROOT = Path(__file__).resolve().parents[1]
PREREG = ROOT / "tests" / "fixtures" / "three_early" / "p33_preregistration.json"
RESULT = ROOT / "analysis" / "three_early_p33_20260911" / "p33_evaluation_result.json"
T_2054 = 1_789_044_844_466


def test_p33_preregistration_frozen():
    prereg = json.loads(PREREG.read_text(encoding="utf-8"))
    assert prereg["extension_replacement"] == "HOLD"
    assert prereg["symbol_selection_for_entry"] == "NOT_IMPLEMENTED"
    assert len(prereg["scenarios"]) >= 3


def test_extension_origin_no_repaint_on_future_append():
    prereg = json.loads(PREREG.read_text(encoding="utf-8"))
    cross = load_cross_market()
    grouped = group_cross_market(cross)
    btc = grouped["BTCUSDT"]
    params = prereg["extension_origin_params"]
    past = tuple(r for r in btc if r.arrival_time_ms <= T_2054)
    before = build_origin_state_causal(
        aggregate_complete(past, as_of_ms=T_2054, width_ms=15 * 60 * 1000),
        side="DOWN", as_of_ms=T_2054, params=params,
    )
    after = build_origin_state_causal(
        aggregate_complete(btc, as_of_ms=T_2054, width_ms=15 * 60 * 1000),
        side="DOWN", as_of_ms=T_2054, params=params,
    )
    assert before and after
    assert before.registered_at_ms == after.registered_at_ms
    assert before.input_hash == after.input_hash


def test_isolated_2054_position_gate_no_candidate():
    prereg = json.loads(PREREG.read_text(encoding="utf-8"))
    p32 = load_p32_preregistration()
    cross = load_cross_market()
    from engine.three_early_shadow.p3_replay import load_market_dataset
    pressure = load_market_dataset()
    diag = position_gate_diagnosis_2054(
        as_of_ms=T_2054, cross_rows=cross, pressure_rows=pressure,
        prereg_p32=p32, prereg_p33=prereg,
    )
    assert diag["produces_candidate"] is False
    assert diag["arm_state"] == "BYPASSED"
    assert len(diag["gates"]) >= 3


def test_cold_start_reports_missing_history():
    prereg = json.loads(PREREG.read_text(encoding="utf-8"))
    p32 = load_p32_preregistration()
    cross = load_cross_market()
    from engine.three_early_shadow.p3_replay import load_market_dataset
    pressure = load_market_dataset()
    diag = cold_start_diagnosis_2054(
        as_of_ms=T_2054, cross_rows=cross, pressure_rows=pressure,
        prereg_p32=p32, prereg_p33=prereg,
    )
    assert diag["arm_start"] == "DISARMED"
    assert diag["missing_historical_conditions"]


def test_evaluation_result_exists_after_run():
    assert RESULT.exists()
    payload = json.loads(RESULT.read_text(encoding="utf-8"))
    assert payload["extension_replacement"] == "HOLD"
    assert len(payload["evaluations"]) == 16
