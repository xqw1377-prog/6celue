"""JQ1 evidence matrix: four domains, no composite score, veto can kill L5."""
from __future__ import annotations

from engine.orthogonal.judgment_quality import (
    DOMAIN_FLOW,
    DOMAIN_PHASE,
    DOMAIN_PRESSURE,
    DOMAIN_STRUCTURE,
    evaluate_evidence_matrix,
)


def test_no_composite_score_field():
    m = evaluate_evidence_matrix(
        {
            "fresh": True,
            "n_valid": 24,
            "direction": "DOWN",
            "direction_ratio": 0.83,
            "median_return": -0.012,
            "pressure_known": True,
            "daily_confirmed_side": "DOWN",
            "h4_confirmed_side": "DOWN",
            "structure_known": True,
            "structure_side": "DOWN",
            "structure_path": "LOWER_HIGH_FAILED_RECLAIM",
            "phase_known": True,
            "phase_hint": "FRESH",
            "breadth_expanding": True,
            "core_down": 3,
        },
        as_of_ms=1,
    )
    d = m.to_dict()
    assert "score" not in d
    for key in ("pressure", "flow", "structure", "phase"):
        assert "score" not in d[key]
        assert "supporting" in d[key]
        assert "contradicting" in d[key]
        assert "hard_veto" in d[key]
    assert m.grants_entry_permission is False


def test_l3_defense_from_flow_without_structure():
    m = evaluate_evidence_matrix(
        {
            "fresh": True,
            "n_valid": 24,
            "direction": "DOWN",
            "direction_ratio": 0.80,
            "median_return": -0.01,
            "btc_role": "NEUTRAL_NO_VETO",
            "core_down": 3,
            "pressure_known": False,
            "structure_known": False,
            "phase_known": False,
        }
    )
    assert m.flow.domain == DOMAIN_FLOW
    assert m.structure.domain == DOMAIN_STRUCTURE
    assert m.structure.status == "UNKNOWN"
    assert m.hint_level == "L3"
    assert m.hint_side == "DOWN"
    assert m.suggested_action == "MR"
    assert m.suggested_blocked_side == "LONG"


def test_l4_requires_three_synced_domains_and_structure():
    flow_only = evaluate_evidence_matrix(
        {
            "fresh": True,
            "n_valid": 24,
            "direction": "DOWN",
            "direction_ratio": 0.80,
            "median_return": -0.01,
            "pressure_known": True,
            "daily_confirmed_side": "DOWN",
            "h4_confirmed_side": "DOWN",
            "structure_known": False,
        }
    )
    assert flow_only.hint_level == "L3"
    synced = evaluate_evidence_matrix(
        {
            "fresh": True,
            "n_valid": 24,
            "direction": "DOWN",
            "direction_ratio": 0.80,
            "median_return": -0.01,
            "pressure_known": True,
            "daily_confirmed_side": "DOWN",
            "h4_confirmed_side": "DOWN",
            "structure_known": True,
            "structure_side": "DOWN",
            "structure_path": "LOWER_HIGH_FAILED_RECLAIM",
            "phase_hint": "FRESH",
            "phase_known": True,
        }
    )
    assert synced.hint_level in {"L4", "L5"}
    assert DOMAIN_PRESSURE in synced.aligned_domains
    assert DOMAIN_STRUCTURE in synced.aligned_domains


def test_hard_veto_cannot_keep_l5_down():
    m = evaluate_evidence_matrix(
        {
            "fresh": True,
            "n_valid": 24,
            "direction": "DOWN",
            "direction_ratio": 0.80,
            "median_return": -0.01,
            "daily_confirmed_side": "DOWN",
            "h4_confirmed_side": "DOWN",
            "pressure_known": True,
            "structure_known": True,
            "structure_side": "DOWN",
            "structure_path": "LOWER_HIGH_FAILED_RECLAIM",
            "breadth_expanding": True,
            "breadth_reversing": True,
            "btc_role": "STRONG_REVERSE_HOLD",
            "core_up": 3,
            "core_down": 0,
        }
    )
    assert m.hard_veto
    assert m.hint_state == "TRANSITION"
    assert m.suggested_action == "NONE"
    assert m.suggested_blocked_side == "BOTH"
    assert m.grants_entry_permission is False


def test_l5_extended_suggests_none_not_chase():
    m = evaluate_evidence_matrix(
        {
            "fresh": True,
            "n_valid": 24,
            "direction": "DOWN",
            "direction_ratio": 0.85,
            "median_return": -0.02,
            "daily_confirmed_side": "DOWN",
            "h4_confirmed_side": "DOWN",
            "pressure_known": True,
            "structure_known": True,
            "structure_side": "DOWN",
            "structure_path": "BELOW_SUPPORT_COMPRESSION",
            "breadth_expanding": True,
            "core_down": 3,
            "phase_known": True,
            "phase_hint": "EXTENDED",
            "atr_traveled": 3.0,
            "volume_climax": True,
        }
    )
    assert m.hint_level in {"L4", "L5"}
    assert m.hint_phase == "EXTENDED"
    assert m.suggested_action == "NONE"


def test_stale_is_none_both_sides():
    m = evaluate_evidence_matrix({"fresh": False, "n_valid": 8, "direction": "DOWN", "direction_ratio": 0.9})
    assert m.flow.status == "STALE"
    assert m.suggested_action == "NONE"
    assert "STALE_OR_THIN_SAMPLE" in m.hard_veto
