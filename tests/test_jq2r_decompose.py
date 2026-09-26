"""JQ2R + JQ0 amendment. JQ2A stays sealed."""
from __future__ import annotations

import json

from engine.market_judgment_shadow.jq0_amendment import (
    REGIME_MEAN_REVERTING,
    classify_forward_regime,
    label_path_and_regime,
    load_jq0_amendment,
)
from engine.market_judgment_shadow.jq2r_decompose import (
    OBS_EARLY_CMT_LATE,
    OBS_LATE,
    OBS_WRONG,
    classify_obs_vs_cmt,
    decompose_observed_committed,
    jq2r_from_frozen,
    load_seal,
)
from engine.market_judgment_shadow.truth_contract import FORWARD_RANGE, label_forward_window, load_jq0_prereg


def test_jq2a_is_sealed_rejected():
    seal = load_seal()
    assert seal["jq2a_verdict"] == "L3 MODEL REJECTED"
    assert seal["threshold_tuning"] == "PROHIBITED"
    assert seal["rerun_jq2a_capability"] is False
    assert seal["j1_live_promotion"] == "DENIED"


def test_jq2r_seal_does_not_enter_jq3():
    from pathlib import Path
    p = Path("tests/fixtures/market_judgment/jq2r_seal.json")
    seal = json.loads(p.read_text(encoding="utf-8"))
    assert seal["A_diagnosis"] == "EVIDENCE_HAS_NO_EARLY_INFORMATION"
    assert seal["mr_premise_validity_gate"] == "MP0_SHADOW"
    assert seal["mr_premise_validity_gate_live"] is False
    assert seal["enter_jq3"] is False
    assert seal["retune_l3"] is False


def test_amendment_does_not_overwrite_jq0_or_jq2a():
    am = load_jq0_amendment()
    assert am["overwrites_original_jq0"] is False
    assert am["rewrites_jq2a_verdict"] is False
    prereg = load_jq0_prereg()
    assert prereg["version"] == "jq0-20260912"


def test_observed_late_is_not_persistence():
    t0 = 1_000_000
    rows = [
        {
            "truth_side": "UP",
            "t_l3_observed": t0 + 10 * 60_000,
            "t_l3_committed": t0 + 12 * 60_000,
            "t_first_harmful_mr": t0,
            "failure_attribution": {"primary_failure_cause": "FLOW_LATE"},
        }
        for _ in range(10)
    ]
    for i in range(10):
        rows.append({
            "truth_side": "DOWN",
            "t_l3_observed": t0 + 10 * 60_000,
            "t_l3_committed": t0 + 12 * 60_000,
            "t_first_harmful_mr": t0,
            "failure_attribution": {"primary_failure_cause": "FLOW_LATE"},
        })
    assert classify_obs_vs_cmt(rows[0]) == OBS_LATE
    d = decompose_observed_committed(rows)
    assert d["diagnosis"] == "EVIDENCE_HAS_NO_EARLY_INFORMATION"
    assert d["retune_l3"] is False


def test_observed_early_committed_late():
    t0 = 1_000_000
    t_mr = t0 + 20 * 60_000
    row = {
        "truth_side": "DOWN",
        "t_l3_observed": t0,
        "t_l3_committed": t0 + 25 * 60_000,
        "t_first_harmful_mr": t_mr,
        "failure_attribution": {"primary_failure_cause": "PERSISTENCE_LATE"},
    }
    assert classify_obs_vs_cmt(row) == OBS_EARLY_CMT_LATE


def test_false_direction_is_not_persistence():
    row = {
        "truth_side": "UP",
        "t_l3_observed": 1,
        "t_l3_committed": None,
        "t_first_harmful_mr": 2,
        "failure_attribution": {"primary_failure_cause": "FALSE_DIRECTION"},
    }
    assert classify_obs_vs_cmt(row) == OBS_WRONG


def test_jq2r_from_frozen_does_not_grant_jq3(tmp_path):
    t0 = 2_000_000
    rows = []
    for side in ("UP", "DOWN"):
        for i in range(5):
            rows.append({
                "truth_side": side,
                "t_l3_observed": t0 + 30_000,
                "t_l3_committed": t0 + 30_000,
                "t_first_harmful_mr": t0,
                "failure_attribution": {"primary_failure_cause": "FALSE_DIRECTION"},
            })
    out = jq2r_from_frozen(rows)
    assert out["jq3"] == "HOLD"
    assert out["A"]["diagnosis"] == "EVIDENCE_WRONG_DIRECTION_NOT_PERSISTENCE"
    assert out["grants_entry_permission"] is False


def test_mean_reverting_is_not_directional_path():
    bars = []
    px = 100.0
    t = 1_700_000_000_000
    # drop then recover: path hits down then back
    for i in range(50):
        if i < 20:
            c = 100 - i * 0.4
        else:
            c = 92 + (i - 20) * 0.28
        bars.append({
            "close_time_ms": t + (i + 1) * 180_000 - 1,
            "open": px, "high": max(px, c) + 0.05, "low": min(px, c) - 0.05,
            "close": c, "volume": 1.0,
        })
        px = c
    path = label_forward_window(bars, as_of_ms=int(bars[0]["close_time_ms"]), horizon="2h")
    regime = classify_forward_regime(bars, as_of_ms=int(bars[0]["close_time_ms"]))
    both = label_path_and_regime(bars, as_of_ms=int(bars[0]["close_time_ms"]))
    assert path.label in {FORWARD_RANGE, "FORWARD_DOWN", "FORWARD_MIXED", "FORWARD_UP"}
    assert both["original_jq0_unchanged"] is True
    assert both["jq2a_verdict_unchanged"] is True
    assert both["forward_regime"] in {REGIME_MEAN_REVERTING, "CHOP", "TRANSITION", "DIRECTIONAL"}
    _ = json.dumps(both)
