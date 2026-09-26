"""P3.10 frozen PROBE value — no new signals, no Arm edits, no threshold search."""
from __future__ import annotations

from engine.three_early_shadow.p310_candidates import lead_status
from engine.three_early_shadow.p310_decision import coverage_and_lead, decide, negative_probe_table
from engine.three_early_shadow.p310_paths import (
    INVALIDATION_FIRST,
    VALID_SPACE_FIRST,
    classify_first_event,
)
from engine.three_early_shadow.p38a_timing import confirmation_lead_minutes


def test_miss_is_labeled_not_dropped():
    assert lead_status(None, has_probe=False) == "MISS_NO_PROBE"
    assert lead_status(45.0, has_probe=True) == "EARLY_BEFORE_BREAKOUT"
    assert lead_status(-30.0, has_probe=True) == "LATE_AFTER_BREAKOUT"
    rows = [
        {"side": "UP", "has_probe": False, "probe_miss": True, "probe_lead_minutes": None, "lead_status": "MISS_NO_PROBE"},
        {"side": "UP", "has_probe": True, "probe_miss": False, "probe_lead_minutes": 20.0, "lead_status": "EARLY_BEFORE_BREAKOUT"},
    ]
    cov = coverage_and_lead(rows)
    assert cov["n_macros"] == 2
    assert cov["n_miss_no_probe"] == 1
    assert cov["median_probe_lead_minutes_among_present"] == 20.0
    assert cov["misses_not_silently_dropped"] is True


def test_p38a_probe_lead_positive_is_early():
    breakout = 1_000_000
    probe = breakout - 60 * 60 * 1000
    assert confirmation_lead_minutes(breakout, probe) == 60.0


def test_first_event_prefers_order_not_mfe_alone():
    assert classify_first_event(
        mfe_pct=1.0, invalidation_ms=2, invalidation_before_mfe=True, valid_space_pct=0.005,
    ) == INVALIDATION_FIRST
    assert classify_first_event(
        mfe_pct=1.0, invalidation_ms=None, invalidation_before_mfe=None, valid_space_pct=0.005,
    ) == VALID_SPACE_FIRST


def test_negative_table_is_not_false_confirm_rate():
    clusters = [
        {"label": "FALSE_BREAK", "labels": ["FALSE_BREAK"], "has_probe": True},
        {"label": "FALSE_BREAK", "labels": ["FALSE_BREAK"], "has_probe": False},
        {"label": "CHOP", "labels": ["CHOP"], "has_probe": True},
        {"label": "SIPHON", "labels": ["SIPHON"], "has_probe": False},
        {"label": "MIXED", "labels": ["CHOP", "SIPHON"], "has_probe": True},
    ]
    tab = negative_probe_table(clusters)
    assert tab["not_false_confirmation_rate"] is True
    assert tab["by_primary_label"]["FALSE_BREAK"]["n_with_probe"] == 1
    assert tab["by_primary_label"]["FALSE_BREAK"]["probe_rate"] == 0.5
    assert tab["by_any_label_in_cluster"]["SIPHON"]["n_clusters_containing"] == 2


def test_decision_does_not_hide_down_with_total_score():
    def pack(lead, n=9, n_eval=5, valid=0.6, fail=0.4):
        return {
            "coverage": {
                "n_macros": n,
                "median_probe_lead_minutes_among_present": lead,
            },
            "path": {
                "n_evaluated_paths": n_eval,
                "valid_space_before_invalidation_rate": valid,
                "invalidation_first_rate": fail,
            },
        }
    rule = {
        "min_val_n_per_side": 3,
        "min_evaluated_paths_per_side": 3,
        "train_val_lead_sign_agreement": True,
    }
    up_ok = pack(30.0)
    down_late = pack(-40.0)
    out = decide(
        val_by_side={"UP": up_ok, "DOWN": down_late},
        train_by_side={"UP": pack(20.0, n=20), "DOWN": pack(-10.0, n=14)},
        trend_probe_rate={"UP": 0.8, "DOWN": 0.5},
        negative={"by_primary_label": {"FALSE_BREAK": {"probe_rate": 0.2}}},
        rule=rule,
    )
    assert out["used_combined_up_down_score"] is False
    assert out["required_zero_negative_probes"] is False
    assert out["ruling"] == "PROBE_LACKS_VALUE"
    assert any("DOWN" in b and "lead_not_before" in b for b in out["blockers"])
