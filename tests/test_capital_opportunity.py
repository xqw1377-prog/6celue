"""Unit tests for SPES v6 Capital Layer / Opportunity Score."""

from __future__ import annotations

import os

import pytest

from engine import capital_opportunity as cap


@pytest.fixture(autouse=True)
def _reset_streak(monkeypatch):
    monkeypatch.setattr(cap, "_STRONG_STREAK", 0)
    monkeypatch.setattr(cap, "_LAST_REGIME", "")
    yield


def test_range_capped_defense():
    d = cap.compute_opportunity(
        regime="RANGE",
        engine_source="",
        side="LONG",
        btc_bias="FLAT",
        breadth_up_ratio=0.9,
        vol_ratio=2.0,
        update_streak=True,
    )
    assert d.score <= 29.0
    assert d.band == cap.BAND_DEFENSE
    assert d.target_leverage <= 15


def test_extreme_requires_strong_trend_world(monkeypatch):
    monkeypatch.setenv("V5_TREND_ATTACK_LEV_ENABLE", "1")
    monkeypatch.setenv("V5_P0_TREND_LEV_CAP", "0")
    # Build streak
    for _ in range(10):
        cap.compute_opportunity(
            regime="STRONG_UP",
            engine_source="TREND",
            side="LONG",
            btc_bias="BULLISH",
            breadth_up_ratio=0.85,
            vol_ratio=1.8,
            update_streak=True,
        )
    d = cap.compute_opportunity(
        regime="STRONG_UP",
        engine_source="TREND",
        side="LONG",
        btc_bias="BULLISH",
        breadth_up_ratio=0.88,
        vol_ratio=1.9,
        update_streak=True,
    )
    assert d.score >= 60.0
    assert d.band in {cap.BAND_ATTACK, cap.BAND_EXTREME}
    assert d.target_leverage >= 20


def test_margin_notional_scales_with_leverage(monkeypatch):
    monkeypatch.setenv("V5_CAPITAL_ACTIVE_PCT", "1.0")
    monkeypatch.setenv("V5_CAPITAL_MAX_MARGIN_PCT", "0")
    wallet = 5000.0
    n10 = cap.notional_from_margin_leverage(wallet, 10)
    n40 = cap.notional_from_margin_leverage(wallet, 40)
    assert abs(n10 - wallet / 7.0 * 10) < 1e-6
    assert abs(n40 / n10 - 4.0) < 1e-9


def test_p0_trend_cap_floors_to_open_min(monkeypatch):
    monkeypatch.setenv("V5_P0_DIRECTIONAL_GUARD", "1")
    monkeypatch.setenv("V5_P0_TREND_LEV_CAP", "5")
    monkeypatch.setenv("V5_OPEN_MIN_LEVERAGE", "10")
    assert cap.p0_trend_leverage_cap() == 10
    monkeypatch.setenv("V5_P0_TREND_LEV_CAP", "12")
    assert cap.p0_trend_leverage_cap() == 12
    monkeypatch.setenv("V5_OPEN_MIN_LEVERAGE", "0")
    monkeypatch.setenv("V5_P0_TREND_LEV_CAP", "5")
    assert cap.p0_trend_leverage_cap() == 5


def test_safe_leverage_caps_wide_stop():
    # 8% stop → 0.6/0.08 = 7x
    lev = cap.safe_leverage_for_stop(entry=100.0, stop_distance=8.0, target=45)
    assert lev == 7


def test_range_does_not_wipe_strong_streak():
    for _ in range(8):
        cap.compute_opportunity(
            regime="STRONG_UP",
            engine_source="TREND",
            side="LONG",
            btc_bias="BULLISH",
            breadth_up_ratio=0.85,
            vol_ratio=1.8,
            update_streak=True,
        )
    assert cap._STRONG_STREAK >= 8
    cap.compute_opportunity(
        regime="RANGE",
        engine_source="",
        side="LONG",
        btc_bias="FLAT",
        breadth_up_ratio=0.5,
        vol_ratio=1.0,
        update_streak=True,
    )
    assert cap._STRONG_STREAK >= 8


def test_margin_sizing_gate():
    assert cap.use_margin_topology_sizing(engine_source="TREND", band="DEFENSE") is True
    assert cap.use_margin_topology_sizing(engine_source="", band="DEFENSE") is True
    assert cap.use_margin_topology_sizing(engine_source="", band="NORMAL") is True
    assert cap.use_margin_topology_sizing(engine_source="MR", band="DEFENSE") is True


def test_topology_constants(monkeypatch):
    monkeypatch.delenv("V5_CAPITAL_MAX_MARGIN_PCT", raising=False)
    monkeypatch.delenv("V5_CAPITAL_ACTIVE_PCT", raising=False)
    monkeypatch.delenv("V5_CAPITAL_RESERVE_PCT", raising=False)
    # Default: no hard wallet% ceiling; fair share = Active50%/7.
    assert abs(cap.max_margin_pct_wallet() - 0.0) < 1e-9
    assert abs(cap.fair_slot_margin_pct() - (0.50 / 7.0)) < 1e-9
    assert cap.capital_max_positions() == 7
    assert abs(cap.reserve_pct() - 0.50) < 1e-9


def test_slot_margin_tracks_wallet(monkeypatch):
    monkeypatch.setenv("V5_CAPITAL_ACTIVE_PCT", "1.0")
    monkeypatch.setenv("V5_CAPITAL_RESERVE_PCT", "0")
    monkeypatch.setenv("V5_CAPITAL_MAX_MARGIN_PCT", "0")
    monkeypatch.setenv("V5_CAPITAL_MAX_POSITIONS", "7")
    for wallet in (3000.0, 5000.0, 8000.0, 10_000.0, 285.54):
        m = cap.margin_budget_usd(wallet)
        assert abs(m - wallet / 7.0) < 1e-6
        assert abs(cap.notional_from_margin_leverage(wallet, 12) - m * 12) < 1e-6
    # Active100%/7 ≈ 40.8 on a 285U wallet (not the old 7%≈20U ceiling).
    assert abs(cap.margin_budget_usd(285.54) - (285.54 / 7.0)) < 1e-6


def test_slot_quality_scale_follows_budget(monkeypatch):
    monkeypatch.setenv("V5_CAPITAL_ACTIVE_PCT", "1.0")
    monkeypatch.setenv("V5_CAPITAL_MAX_MARGIN_PCT", "0")
    wallet = 8000.0
    lev = 12
    raw = cap.notional_from_margin_leverage(wallet, lev)
    shrunk = cap.apply_slot_quality_scale(raw, lev, 0.4, wallet_usd=wallet)
    margin = shrunk / float(lev)
    assert abs(margin - wallet / 7.0 * 0.4) < 1e-6


def test_optional_absolute_clamp_via_env(monkeypatch):
    monkeypatch.setenv("V5_CAPITAL_ACTIVE_PCT", "1.0")
    monkeypatch.setenv("V5_CAPITAL_MAX_MARGIN_PCT", "0")
    monkeypatch.setenv("V5_CAPITAL_SLOT_MARGIN_MIN", "200")
    monkeypatch.setenv("V5_CAPITAL_SLOT_MARGIN_MAX", "400")
    assert abs(cap.margin_budget_usd(10_000.0) - 400.0) < 1e-6
    # Fair share 700/7=100 < MIN200, and Active leftover can fund the floor.
    assert abs(cap.margin_budget_usd(700.0) - 200.0) < 1e-6


def test_active_pct_strong_trend_uses_full_pool(monkeypatch):
    monkeypatch.setenv("V5_CAPITAL_ACTIVE_PCT", "0.50")
    assert abs(cap.active_pct_for_context(engine_source="MR", regime="RANGE") - 0.50) < 1e-9
    assert abs(cap.active_pct_for_context(engine_source="MR", regime="STRONG_UP") - 1.0) < 1e-9
    assert abs(cap.active_pct_for_context(engine_source="TREND", regime="RANGE") - 1.0) < 1e-9


def test_trend_uses_full_wallet_and_same_direction_slots(monkeypatch):
    monkeypatch.setenv("V5_CAPITAL_ACTIVE_PCT", "0.50")
    monkeypatch.setenv("V5_CAPITAL_RESERVE_PCT", "0.50")
    monkeypatch.setenv("V5_CAPITAL_MAX_MARGIN_PCT", "0")
    monkeypatch.setenv("V5_MAX_SAME_DIRECTION", "4")
    monkeypatch.setenv("V5_CAPITAL_MAX_POSITIONS", "7")
    monkeypatch.setenv("V5_P0_TREND_LEV_CAP", "28")
    monkeypatch.setenv("V5_P0_DIRECTIONAL_GUARD", "1")
    monkeypatch.setenv("V5_OPEN_MIN_LEVERAGE", "10")
    assert abs(cap.fair_slot_margin_pct(engine_source="TREND") - 0.25) < 1e-9
    assert abs(cap.fair_slot_margin_pct() - (0.50 / 7.0)) < 1e-9
    d = cap.compute_opportunity(
        regime="STRONG_UP",
        engine_source="TREND",
        side="LONG",
        btc_bias="BULLISH",
        update_streak=False,
        directional_bias="STRONG_UP",
    )
    assert d.max_positions == 4
    assert abs(d.active_pct - 1.0) < 1e-9
    assert abs(d.reserve_pct - 0.0) < 1e-9
    assert abs(d.margin_pct_wallet - 1.0) < 1e-9
    assert d.target_leverage == 28
    assert d.band == cap.BAND_ATTACK
    wallet = 280.0
    n = cap.notional_from_margin_leverage(wallet, d.target_leverage, decision=d)
    assert abs(n - wallet * 28) < 1e-6


def test_trend_grade_scales_leverage_and_strong_uses_full_margin(monkeypatch):
    monkeypatch.setenv("V5_P0_DIRECTIONAL_GUARD", "1")
    monkeypatch.setenv("V5_P0_TREND_LEV_CAP", "28")
    monkeypatch.setenv("V5_OPEN_MIN_LEVERAGE", "10")
    monkeypatch.setenv("V5_CAPITAL_LEV_DEFENSE", "12")
    monkeypatch.setenv("V5_CAPITAL_LEV_NORMAL", "18")
    monkeypatch.setenv("V5_CAPITAL_LEV_ATTACK", "28")
    monkeypatch.setenv("V5_TREND_ATTACK_LEV_ENABLE", "0")
    weak = cap.compute_opportunity(
        regime="RANGE",
        engine_source="TREND",
        side="LONG",
        directional_bias="WEAK_UP",
        update_streak=False,
    )
    assert weak.target_leverage == 12
    assert abs(weak.margin_pct_wallet - 0.25) < 1e-9
    clear = cap.compute_opportunity(
        regime="TREND_UP",
        engine_source="TREND",
        side="LONG",
        directional_bias="CLEAR_UP",
        update_streak=False,
    )
    assert clear.target_leverage == 18
    assert abs(clear.margin_pct_wallet - 0.25) < 1e-9
    strong = cap.compute_opportunity(
        regime="STRONG_UP",
        engine_source="TREND",
        side="LONG",
        directional_bias="STRONG_UP",
        update_streak=False,
    )
    assert strong.target_leverage == 28
    assert abs(strong.margin_pct_wallet - 1.0) < 1e-9
    assert "strong_trend_full_wallet" in strong.reason


def test_last_slot_can_go_below_fair_share(monkeypatch):
    monkeypatch.setenv("V5_CAPITAL_ACTIVE_PCT", "0.50")
    monkeypatch.setenv("V5_CAPITAL_MAX_MARGIN_PCT", "0")
    wallet = 5000.0
    # Active leftover 120U < Active/7 → do not force the fair share.
    m = cap.margin_budget_usd(wallet, margin_used_usd=2380.0)
    assert abs(m - 120.0) < 1e-6