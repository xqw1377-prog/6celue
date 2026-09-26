"""P3.8B manifest, upsert conflicts, reverify."""
from __future__ import annotations

import polars as pl

from engine.three_early_shadow.p38b_reverify import compare_coverage
from engine.three_early_shadow.p38b_sync_audit import audit_sync_script
from engine.three_early_shadow.p38b_upsert import detect_conflicts


def test_sync_audit_is_3m_not_daily():
    audit = audit_sync_script()
    assert audit["is_daily_only"] is False
    assert audit["default_interval"] == "3m"
    assert audit["contract_type"] == "USDT-M perpetual futures"


def test_detect_ohlcv_conflict():
    existing = pl.DataFrame({
        "timestamp": [1000, 1180000],
        "open": [1.0, 2.0],
        "high": [1.1, 2.1],
        "low": [0.9, 1.9],
        "close": [1.05, 2.05],
        "volume": [10.0, 20.0],
    })
    incoming = pl.DataFrame({
        "timestamp": [1000],
        "open": [1.0],
        "high": [1.1],
        "low": [0.9],
        "close": [9.99],
        "volume": [10.0],
    })
    conflicts = detect_conflicts(existing, incoming)
    assert len(conflicts) == 1
    assert conflicts[0]["field"] == "close"


def test_missing_fetch_windows_prefix_and_suffix():
    from engine.three_early_shadow.p38b_upsert import missing_fetch_windows
    existing = pl.DataFrame({"timestamp": [2000, 2180000]})
    windows = missing_fetch_windows(existing, 1000, 4000000)
    assert windows[0] == (1000, 2000)
    assert windows[1][0] == 2180000 + 180000
    assert windows[1][1] == 4000000


def test_compare_coverage_diff():
    before = [{
        "macro_regime_id": "m1",
        "side": "UP",
        "eligible_for_full_candidate_evaluation": False,
        "pool_completeness": {"target_btc_complete": False},
        "blocking_dimensions": ["target_btc"],
    }]
    after = [{
        "macro_regime_id": "m1",
        "side": "UP",
        "eligible_for_full_candidate_evaluation": True,
        "pool_completeness": {"target_btc_complete": True},
        "blocking_dimensions": [],
    }]
    cmp = compare_coverage(before, after)
    assert cmp["diff_count"] == 1
    assert cmp["after"]["eligible_by_side"]["UP"] == 1


def test_frozen_reverify_keeps_macro_ids():
    from engine.three_early_shadow.p38b_reverify import apply_pools_to_frozen_row
    row = {
        "macro_regime_id": "m1",
        "side": "UP",
        "as_of_ms": 1,
        "eligible_for_full_candidate_evaluation": False,
        "pool_completeness": {"target_btc_complete": False},
        "blocking_dimensions": ["target_btc"],
        "gaps": {
            "structure": {"complete": True},
            "propagation": {"complete": True},
            "behavior": {"complete": True},
            "freshness": {"complete": True},
        },
    }
    pools = {
        "target_btc": {"status": "ELIGIBLE"},
        "core_confirmation_pool": [],
        "target_btc_complete": True,
        "core_confirmation_pool_complete": True,
        "dynamic_breadth_pool_complete": True,
        "dynamic_breadth_status": "ELIGIBLE",
        "eligible_alt_count": 4,
        "breadth_threshold_alts": 4,
        "eligible_alts_sample": ["A", "B", "C", "D"],
    }
    out = apply_pools_to_frozen_row(row, pools)
    assert out["macro_regime_id"] == "m1"
    assert out["eligible_for_full_candidate_evaluation"] is True
    assert out["blocking_dimensions"] == []
