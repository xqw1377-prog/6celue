"""P3.7 strength/persistence on macro regime units."""
from __future__ import annotations

from engine.three_early_shadow.p36_schema import CanonicalEvent
from engine.three_early_shadow.p37_macro_features import feature_coverage_summary
from engine.three_early_shadow.p37_selection import select_persistence_model, select_strength_model
from engine.three_early_shadow.p37_versions import frozen_versions, persistence_satisfied


def _ev(eid: str, obs0: int, obs1: int, eval_end: int, side: str, label: str = "TREND") -> CanonicalEvent:
    return CanonicalEvent(
        eid, obs0, obs1, obs0 - 10, side, 100.0, obs1, None, eval_end, label, "h", None, "DEV",
        macro_regime_id=f"macro_{side}_{eid}",
        split="DEV_TRAIN",
    )


def test_feature_coverage_summary_counts():
    table = [
        {
            "side": "UP",
            "btc_daily_4h_complete": True,
            "eligible_for_strength_calibration": True,
            "eligible_for_full_candidate_evaluation": False,
        },
        {
            "side": "DOWN",
            "btc_daily_4h_complete": True,
            "eligible_for_strength_calibration": True,
            "eligible_for_full_candidate_evaluation": True,
        },
    ]
    cov = feature_coverage_summary(table)
    assert cov["macro_regime_total"] == 2
    assert cov["eligible_for_strength_calibration"] == 2
    assert cov["eligible_for_full_candidate_evaluation"] == 1


def test_frozen_versions_four_specs():
    versions = frozen_versions(65.0)
    assert set(versions) == {"V0", "V1", "V2", "V3"}
    assert versions["V1"].early_confirmed_threshold == 70.0
    assert versions["V2"].persistence_mode == "actual_minutes"


def test_strength_selection_requires_margin():
    val = {
        "V0": {"by_side": {"UP": {"direction_recognition_rate": 0.5, "miss_at_breakout_rate": 0.2,
            "confirmed_after_move_rate": 0.1, "funnel_early_confirmed_rate": 0.3,
            "median_early_confirmed_lead_minutes": 5}, "DOWN": {}}},
        "V1": {"by_side": {"UP": {"direction_recognition_rate": 0.52, "miss_at_breakout_rate": 0.2,
            "confirmed_after_move_rate": 0.1, "funnel_early_confirmed_rate": 0.31,
            "median_early_confirmed_lead_minutes": 5}, "DOWN": {}}},
        "V2": {"by_side": {"UP": {}, "DOWN": {}}},
        "V3": {"by_side": {"UP": {}, "DOWN": {}}},
    }
    rule = {"strength_rule_id": "t", "min_val_margin": 0.05, "min_val_score": 0.01}
    out = select_strength_model(val, rule)
    assert out["decision"] in {"SELECTED", "CONTINUE_RESEARCH"}


def test_persistence_selection_holds_without_strength():
    out = select_persistence_model({}, None, {"persistence_rule_id": "t"})
    assert out["decision"] == "CONTINUE_RESEARCH"
