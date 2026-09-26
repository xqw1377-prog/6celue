"""P3.4 development-set selection: hash lock, outcomes, time layers, selection rules."""
from __future__ import annotations

import json
from collections import defaultdict
from pathlib import Path

from engine.three_early_shadow.p2_replay import sha256_file
from engine.three_early_shadow.p3_replay import load_cross_market, group_cross_market
from engine.three_early_shadow.p34_outcomes import evaluate_candidate_outcome
from engine.three_early_shadow.p34_selection import apply_arm_selection, apply_ext_selection
from engine.three_early_shadow.p34_time_layers import report_time_layers
from analysis.three_early.run_p34_selection import load_p34, verify_locked_hashes

ROOT = Path(__file__).resolve().parents[1]
PREREG = ROOT / "tests" / "fixtures" / "three_early" / "p34_preregistration.json"
T_2054 = 1_789_044_844_466


def test_p34_locks_p33_hashes():
    prereg = load_p34()
    check = verify_locked_hashes(prereg)
    assert check["pass"] is True
    assert prereg["evaluation_universe"] == "BTC_DIRECTION_ONLY"
    assert prereg["formal_oos_evaluation"] == "HOLD"


def test_p34_new_scenarios_cover_required_types():
    prereg = load_p34()
    types = {s["type"] for s in prereg["p34_new_scenarios"]}
    assert {
        "SHARP_DROP", "SLOW_DROP", "SHARP_RALLY", "SLOW_RALLY",
        "FALSE_BREAKOUT", "CHOP", "BTC_SIPHON", "PULLBACK_CONTINUATION",
    } <= types


def test_arm_selection_splits_continue():
    rule = load_p34()["arm_selection_rule"]
    per_exp = {
        "P32_ARM_ONLY": {
            "by_side": {
                "UP": {"median_net": 0.8, "missed_trends": 0},
                "DOWN": {"median_net": 0.1, "missed_trends": 0},
            }
        },
        "P32_COMBINED": {
            "by_side": {
                "UP": {"median_net": 0.1, "missed_trends": 0},
                "DOWN": {"median_net": 0.9, "missed_trends": 0},
            }
        },
    }
    out = apply_arm_selection(per_exp, rule)
    assert out["decision"] == "CONTINUE_RESEARCH"
    assert out["winner"] is None


def test_extension_selection_does_not_use_2054_alone():
    rule = load_p34()["extension_selection_rule"]
    counts = {
        "P3_GLOBAL_FORMULA": {
            "UP": defaultdict(int, {"TRUE_BLOCK": 1, "CORRECT_ALLOW": 1, "FALSE_BLOCK": 1, "MISSED_BLOCK": 1}),
            "DOWN": defaultdict(int, {"TRUE_BLOCK": 1, "CORRECT_ALLOW": 1, "FALSE_BLOCK": 1, "MISSED_BLOCK": 1}),
        },
        "ORIGIN_CANDIDATE_PATH": {
            "UP": defaultdict(int, {"TRUE_BLOCK": 2, "CORRECT_ALLOW": 1, "FALSE_BLOCK": 1, "MISSED_BLOCK": 1}),
            "DOWN": defaultdict(int, {"TRUE_BLOCK": 1, "CORRECT_ALLOW": 1, "FALSE_BLOCK": 0, "MISSED_BLOCK": 1}),
        },
    }
    out = apply_ext_selection(counts, disagree_2054=True, rule=rule)
    assert out["decision"] == "CONTINUE_RESEARCH"


def test_time_layers_report_three_clocks():
    prereg33 = json.loads(
        (ROOT / "tests/fixtures/three_early/p33_preregistration.json").read_text(encoding="utf-8")
    )
    grouped = group_cross_market(load_cross_market())
    report = report_time_layers(
        grouped["BTCUSDT"], as_of_ms=T_2054, side="DOWN",
        params=prereg33["extension_origin_params"],
    )
    assert report.last_confirmed_15m_end_ms == 1_789_044_300_000
    assert report.developing_3m_count >= 1
    assert report.as_of_ms == T_2054


def test_candidate_outcome_not_evaluated_without_forward_bars():
    out = evaluate_candidate_outcome(
        as_of_ms=T_2054, side="DOWN", action="PROBE", entry_price=77000,
        invalidation=78195.7, btc_rows=[], horizon_ms=3600000,
        first_segment_ms=900000, fee_pct=0.0004, valid_space_pct=0.005,
    )
    assert out.status == "NOT_EVALUATED"
