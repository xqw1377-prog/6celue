"""P3.8A eligibility, timing convention, late attribution."""
from __future__ import annotations

from engine.three_early_shadow.p38a_eligibility import classify_symbol_eligibility, diagnose_pools
from engine.three_early_shadow.p38a_late_attribution import _cadence_wait_minutes
from engine.three_early_shadow.p38a_timing import confirmation_lead_minutes, legacy_lead_minutes_wrong_sign, timing_bundle
from engine.three_early_shadow.p36b_universe import SymbolMeta


MS_PER_MIN = 60 * 1000
MS_PER_DAY = 24 * 60 * 60 * 1000


def _meta(local_start: int, local_end: int) -> SymbolMeta:
    return SymbolMeta(
        symbol="BTCUSDT",
        listing_start_ms=local_start,
        listing_end_ms=local_end,
        bars_15m=(),
    )


def test_timing_convention_positive_is_early():
    breakout = 1_000_000
    confirm = 1_000_000 - 270 * MS_PER_MIN
    assert confirmation_lead_minutes(breakout, confirm) == 270.0
    assert legacy_lead_minutes_wrong_sign(breakout, confirm) == -270.0
    bundle = timing_bundle(breakout, confirm)
    assert bundle["timing_interpretation"] == "EARLY_BEFORE_BREAKOUT"


def test_timing_convention_legacy_positive_flags_sign_error():
    breakout = 1_000_000
    confirm = 1_000_000 + 270 * MS_PER_MIN
    legacy = legacy_lead_minutes_wrong_sign(breakout, confirm)
    assert legacy == 270.0
    bundle = timing_bundle(breakout, confirm)
    assert bundle["confirmation_lead_minutes"] == -270.0
    assert bundle["legacy_field_status"].startswith("SIGN_CONVENTION_ERROR")


def test_timing_convention_negative_is_late():
    breakout = 1_000_000
    confirm = 1_000_000 + 270 * MS_PER_MIN
    assert confirmation_lead_minutes(breakout, confirm) == -270.0
    assert timing_bundle(breakout, confirm)["timing_interpretation"] == "LATE_AFTER_BREAKOUT"


def test_source_history_missing_not_listing_insufficient():
    as_of = 1_700_000_000_000
    local_start = as_of - 30 * MS_PER_DAY
    meta = _meta(local_start, as_of + MS_PER_DAY)
    registry = {
        "BTCUSDT": type("R", (), {"instrument_listing_ms": as_of - 2000 * MS_PER_DAY, "source": "test"})(),
    }
    row = classify_symbol_eligibility(
        "BTCUSDT", as_of, meta, registry,
        min_history_days=90, liquidity_window_days=30, min_median_notional=1.0,
    )
    assert row["status"] == "SOURCE_HISTORY_MISSING"
    assert row["repairable"] is True


def test_cadence_marginal_capped_at_one_bar():
    three_ms = 1_000_000
    early_ms = three_ms + 45 * MS_PER_MIN
    assert _cadence_wait_minutes(three_ms, early_ms) == 15.0


def test_diagnose_pools_separates_btc_from_core():
    as_of = 1_700_000_000_000
    metas = {}
    registry = {}
    pools = diagnose_pools(
        as_of, metas, registry,
        min_history_days=90, liquidity_window_days=30, min_median_notional=1.0,
    )
    assert pools["target_btc_complete"] is False
    assert pools["core_confirmation_pool_complete"] is False
    assert pools["dynamic_breadth_status"] == "BREADTH_INSUFFICIENT"
