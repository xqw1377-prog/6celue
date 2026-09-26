"""P3.8C eligibility audit — reason split and core-all-must-pass."""
from __future__ import annotations

from engine.three_early_shadow.p38c_eligibility_audit import (
    LIQUIDITY_UNIT,
    classify_transition_cause,
    split_fail_gate,
)


def test_liquidity_is_usdt_per_15m_not_coin_count():
    assert LIQUIDITY_UNIT["not_coin_count"] is True
    assert LIQUIDITY_UNIT["not_daily_volume"] is True
    assert "USDT" in LIQUIDITY_UNIT["notional_unit"]
    assert "30" in LIQUIDITY_UNIT["window"]


def test_split_liquidity_from_listing_age():
    assert split_fail_gate({
        "status": "LISTED_HISTORY_INSUFFICIENT",
        "detail": "liquidity below threshold median=2561652",
    }) == "LIQUIDITY_BELOW_THRESHOLD"
    assert split_fail_gate({
        "status": "LISTED_HISTORY_INSUFFICIENT",
        "detail": "instrument listed but age < 90d at as_of",
    }) == "LISTED_AGE_INSUFFICIENT"
    assert split_fail_gate({"status": "SOURCE_HISTORY_MISSING"}) == "SOURCE_HISTORY_MISSING"


def test_pass_to_fail_core_exclusion_cause():
    before = {
        "eligible_for_full_candidate_evaluation": True,
        "gaps": {"dynamic_breadth": {"eligible_alts_sample": ["ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT"]}},
        "blocking_dimensions": [],
    }
    after = {
        "eligible_for_full_candidate_evaluation": False,
        "gaps": {
            "dynamic_breadth": {"eligible_alts_sample": ["XRPUSDT"]},
            "core_confirmation_pool": [{"symbol": "BNBUSDT", "status": "ELIGIBLE"}],
        },
        "blocking_dimensions": ["dynamic_breadth"],
    }
    assert classify_transition_cause(before, after) == "CONTRACT_CORE_EXCLUDED_FROM_BREADTH"
