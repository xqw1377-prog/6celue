import time

import pytest

from engine.live import open_quality as oq


@pytest.fixture(autouse=True)
def _disable_cn_session_breadth(monkeypatch):
    from engine.book_spine import BookSpineManager
    from engine.btc_shock_reversal import BtcShockReversalManager

    monkeypatch.setenv("V5_CN_BREADTH_ENABLE", "0")
    monkeypatch.setenv("V5_P0_DIRECTIONAL_GUARD", "0")
    from engine.engine_handover import EngineHandoverManager, HandoverSnapshot
    from engine.orthogonal import runtime as rt
    EngineHandoverManager.reset()
    EngineHandoverManager.get()._snap = HandoverSnapshot(facts_fresh=True, regime="RANGE")
    BtcShockReversalManager.reset()
    BookSpineManager.reset()
    rt._LAST_PORTFOLIO_DECISION = None
    yield
    EngineHandoverManager.reset()
    BtcShockReversalManager.reset()
    BookSpineManager.reset()
    rt._LAST_PORTFOLIO_DECISION = None


def test_omega_stability_blocks_confirm_spike(monkeypatch):
    monkeypatch.setenv("V5_OPEN_MAX_OMEGA", "8")
    monkeypatch.setenv("V5_OMEGA_UNSTABLE_MULT", "2.5")
    assert oq.check_omega_stability(3.2, 3.8)[0] is True
    ok, reason = oq.check_omega_stability(3.2, 9.5)
    assert ok is False
    assert "OmegaSpike" in reason or "OmegaUnstable" in reason
    ok2, reason2 = oq.check_omega_stability(3.8, 22.0)
    assert ok2 is False
    assert "OmegaUnstable" in reason2 or "OmegaSpike" in reason2


def test_evaluate_open_quality_pending_omega(monkeypatch):
    monkeypatch.setenv("OPEN_ALLOW_TIERS", "SA")
    monkeypatch.setenv("V5_OPEN_MIN_OMEGA", "2.0")
    monkeypatch.setenv("V5_OPEN_MAX_OMEGA", "8")
    monkeypatch.setenv("V5_FLAT_BLOCK_ALL", "0")
    monkeypatch.setenv("V5_REQUIRE_BTC_TREND", "0")
    monkeypatch.setenv("V5_REQUIRE_SYMBOL_ALIGN", "0")
    monkeypatch.setenv("V5_BLOCK_COUNTER_TREND", "0")
    monkeypatch.setenv("V5_SL_COOLDOWN_ENABLE", "0")
    ok, _ = oq.evaluate_open_quality(
        3.8, symbol="ORDIUSDT", side="SHORT", tier="A",
        btc_bias="SHORT", symbol_bias="SHORT", pending_omega=3.2,
    )
    assert ok is True
    ok2, reason2 = oq.evaluate_open_quality(
        22.0, symbol="ORDIUSDT", side="SHORT", tier="A",
        btc_bias="SHORT", symbol_bias="SHORT", pending_omega=3.8,
    )
    assert ok2 is False
    assert "Omega" in reason2


def test_omega_gate(monkeypatch):
    monkeypatch.setenv("V5_OPEN_MIN_OMEGA", "1.5")
    monkeypatch.setenv("V5_OPEN_MAX_OMEGA", "8")
    assert oq.check_omega_gate(1.6)[0] is True
    ok_low, reason_low = oq.check_omega_gate(0.5)
    assert ok_low is False
    assert "OmegaTooLow" in reason_low
    assert oq.check_omega_gate(12.0)[0] is False


def test_omega_unavailable_not_collapsed_to_too_low(monkeypatch):
    monkeypatch.setenv("V5_OPEN_MIN_OMEGA", "2.0")
    monkeypatch.setenv("V5_OPEN_MAX_OMEGA", "8")
    import math

    assert math.isnan(oq.coerce_omega(None))
    assert math.isnan(oq.coerce_omega(float("nan")))
    assert oq.coerce_omega(0.0) == 0.0
    assert oq.coerce_omega(2.5) == 2.5

    ok, reason = oq.check_omega_gate(float("nan"))
    assert ok is False
    assert reason == "OmegaUnavailable"

    ok0, reason0 = oq.check_omega_gate(0.0)
    assert ok0 is False
    assert reason0 == "OmegaUnavailable"

    ok_none, reason_none = oq.check_omega_gate(oq.coerce_omega(None))
    assert ok_none is False
    assert reason_none == "OmegaUnavailable"

    ok_q, q_reason = oq.evaluate_open_quality(
        float("nan"), symbol="ETHUSDT", side="LONG", tier="S",
        btc_bias="BULLISH", symbol_bias="BULLISH",
    )
    assert ok_q is False
    assert "OmegaUnavailable" in q_reason


def test_tier_gate(monkeypatch):
    monkeypatch.setenv("OPEN_ALLOW_TIERS", "SA")
    assert oq.check_tier_gate("S")[0] is True
    assert oq.check_tier_gate("A")[0] is True
    ok, reason = oq.check_tier_gate("B")
    assert ok is False
    assert "TierBlocked" in reason


def test_tier_b_omega_floor(monkeypatch):
    monkeypatch.setenv("OPEN_ALLOW_TIERS", "SAB")
    monkeypatch.setenv("V5_OPEN_MIN_OMEGA", "1.0")
    monkeypatch.setenv("V5_OPEN_MIN_OMEGA_TIER_B", "1.5")
    monkeypatch.setenv("V5_OPEN_MAX_OMEGA", "25")
    monkeypatch.setenv("V5_FLAT_BLOCK_ALL", "0")
    monkeypatch.setenv("V5_REQUIRE_BTC_TREND", "0")
    monkeypatch.setenv("V5_REQUIRE_SYMBOL_ALIGN", "0")
    monkeypatch.setenv("V5_BLOCK_COUNTER_TREND", "0")
    monkeypatch.setenv("V5_SL_COOLDOWN_ENABLE", "0")
    ok_low, reason = oq.check_tier_omega_floor("B", 1.06)
    assert ok_low is False
    assert "TierBOmegaTooLow" in reason
    assert oq.check_tier_omega_floor("B", 1.6)[0] is True
    assert oq.check_tier_omega_floor("A", 1.06)[0] is True
    ok_q, q_reason = oq.evaluate_open_quality(
        1.06, symbol="ADAUSDT", side="LONG", tier="B",
        btc_bias="LONG", symbol_bias="LONG",
    )
    assert ok_q is False
    assert "TierBOmegaTooLow" in q_reason


def test_sl_cooldown(monkeypatch):
    monkeypatch.setenv("V5_SL_COOLDOWN_ENABLE", "1")
    monkeypatch.setenv("V5_SL_COOLDOWN_S", "3600")
    monkeypatch.setenv("V5_SL_COOLDOWN_SAME_SIDE_ONLY", "0")
    oq.clear_sl_cooldown("AAAUSDT")
    assert oq.check_sl_cooldown("AAAUSDT")[0] is False
    oq.mark_sl_cooldown("AAAUSDT", side="LONG", reason="sl")
    blocked, reason = oq.check_sl_cooldown("AAAUSDT", side="LONG")
    assert blocked is True
    assert "SlCooldown" in reason
    assert oq.check_sl_cooldown("AAAUSDT", side="SHORT")[0] is True
    oq.clear_sl_cooldown("AAAUSDT")


def test_tier_sa_blocks_b(monkeypatch):
    monkeypatch.setenv("OPEN_ALLOW_TIERS", "SA")
    monkeypatch.setenv("V5_OPEN_MIN_OMEGA", "1.0")
    monkeypatch.setenv("V5_OPEN_MAX_OMEGA", "12")
    monkeypatch.setenv("V5_FLAT_BLOCK_ALL", "0")
    monkeypatch.setenv("V5_REQUIRE_BTC_TREND", "0")
    monkeypatch.setenv("V5_REQUIRE_SYMBOL_ALIGN", "0")
    monkeypatch.setenv("V5_BLOCK_COUNTER_TREND", "0")
    monkeypatch.setenv("V5_SL_COOLDOWN_ENABLE", "0")
    ok, reason = oq.evaluate_open_quality(
        1.68, symbol="ENAUSDT", side="SHORT", tier="B",
        btc_bias="SHORT", symbol_bias="SHORT",
    )
    assert ok is False
    assert "TierBlocked" in reason


def test_sl_cooldown_same_side_only(monkeypatch):
    monkeypatch.setenv("V5_SL_COOLDOWN_ENABLE", "1")
    monkeypatch.setenv("V5_SL_COOLDOWN_S", "3600")
    monkeypatch.setenv("V5_SL_COOLDOWN_SAME_SIDE_ONLY", "1")
    oq.clear_sl_cooldown("BBBUSDT")
    oq.mark_sl_cooldown("BBBUSDT", side="LONG", reason="sl")
    assert oq.check_sl_cooldown("BBBUSDT", side="LONG")[0] is True
    assert oq.check_sl_cooldown("BBBUSDT", side="SHORT")[0] is False
    oq.clear_sl_cooldown("BBBUSDT")


def test_flat_block_all(monkeypatch):
    monkeypatch.setenv("V5_REGIME_FLAT_GATE_ENABLE", "1")
    monkeypatch.setenv("V5_REQUIRE_BTC_TREND", "1")
    monkeypatch.setenv("V5_FLAT_BLOCK_ALL", "1")
    ok, reason = oq.check_regime_gate(4.0, tier="S", side="LONG", btc_bias="FLAT", symbol_bias="LONG")
    assert ok is False
    assert "BtcTrendRequired" in reason
    ok2, r2 = oq.check_regime_gate(4.0, tier="S", side="LONG", btc_bias="FLAT", symbol_bias="FLAT")
    assert ok2 is False
    assert "BtcTrendRequired" in r2 or "FlatBlockAll" in r2


def test_btc_flat_allows_aligned_symbol(monkeypatch):
    """BTC 震荡时，本币有方向且顺势仍可开；双平挡 A，放行足够强的 S。"""
    monkeypatch.setenv("V5_REGIME_FLAT_GATE_ENABLE", "1")
    monkeypatch.setenv("V5_REQUIRE_BTC_TREND", "0")
    monkeypatch.setenv("V5_FLAT_BLOCK_ALL", "1")
    monkeypatch.setenv("V5_FLAT_ALLOW_TIER_S", "1")
    monkeypatch.setenv("V5_OPEN_MIN_OMEGA_FLAT", "3.0")
    monkeypatch.setenv("V5_REQUIRE_SYMBOL_ALIGN", "1")
    monkeypatch.setenv("V5_BLOCK_COUNTER_TREND", "1")
    ok, _ = oq.check_regime_gate(
        2.2, tier="A", side="LONG", btc_bias="FLAT", symbol_bias="BULLISH"
    )
    assert ok is True
    ok_a, r_a = oq.check_regime_gate(
        4.0, tier="A", side="LONG", btc_bias="FLAT", symbol_bias="FLAT"
    )
    assert ok_a is False
    assert "FlatBlockAll" in r_a
    ok_s, _ = oq.check_regime_gate(
        4.0, tier="S", side="LONG", btc_bias="FLAT", symbol_bias="FLAT"
    )
    assert ok_s is True


def test_s_tier_symbol_flat_allowed_when_btc_aligned(monkeypatch):
    monkeypatch.setenv("V5_REGIME_FLAT_GATE_ENABLE", "1")
    monkeypatch.setenv("V5_REQUIRE_BTC_TREND", "0")
    monkeypatch.setenv("V5_FLAT_ALLOW_TIER_S", "1")
    monkeypatch.setenv("V5_OPEN_MIN_OMEGA_FLAT", "3.0")
    monkeypatch.setenv("V5_REQUIRE_SYMBOL_ALIGN", "1")
    monkeypatch.setenv("V5_BLOCK_COUNTER_TREND", "1")
    ok, _ = oq.check_regime_gate(
        3.8, tier="S", side="LONG", btc_bias="LONG", symbol_bias="FLAT"
    )
    assert ok is True
    ok_a, reason = oq.check_regime_gate(
        2.4, tier="A", side="LONG", btc_bias="LONG", symbol_bias="FLAT"
    )
    assert ok_a is False
    assert "SymbolTrendRequired" in reason


def test_live_confirm_bars_caps_and_s_tier(monkeypatch):
    monkeypatch.setenv("V5_LIVE_CONFIRM_BARS_MAX", "3")
    monkeypatch.setenv("V5_LIVE_CONFIRM_BARS_S", "1")
    monkeypatch.setenv("SIGNAL_TIER_S_OMEGA", "3.5")
    assert oq.live_confirm_bars(8, tier="A", omega=2.4) == 3
    assert oq.live_confirm_bars(8, tier="S", omega=4.0) == 1
    assert oq.live_confirm_bars(1, tier="A", omega=2.2) == 1
    assert oq.live_confirm_bars(5, tier="", omega=4.2) == 1
    assert oq.live_confirm_bars(0, tier="A", omega=2.2) == 1


def test_aligned_trend_passes(monkeypatch):
    monkeypatch.setenv("V5_REGIME_FLAT_GATE_ENABLE", "1")
    monkeypatch.setenv("V5_REQUIRE_BTC_TREND", "1")
    monkeypatch.setenv("V5_BLOCK_COUNTER_TREND", "1")
    monkeypatch.setenv("V5_REQUIRE_SYMBOL_ALIGN", "1")
    ok, _ = oq.check_regime_gate(
        2.2, tier="A", side="LONG", btc_bias="LONG", symbol_bias="LONG"
    )
    assert ok is True
    ok2, _ = oq.check_regime_gate(
        2.2, tier="A", side="LONG", btc_bias="BULLISH", symbol_bias="STRONG_BULLISH"
    )
    assert ok2 is True


def test_counter_trend_blocked(monkeypatch):
    monkeypatch.setenv("V5_REGIME_FLAT_GATE_ENABLE", "1")
    monkeypatch.setenv("V5_REQUIRE_BTC_TREND", "1")
    monkeypatch.setenv("V5_BLOCK_COUNTER_TREND", "1")
    monkeypatch.setenv("V5_REQUIRE_SYMBOL_ALIGN", "0")
    ok, reason = oq.check_regime_gate(
        6.0, tier="S", side="SHORT", btc_bias="LONG", symbol_bias="SHORT"
    )
    assert ok is False
    assert "CounterTrendBlocked" in reason


def test_symbol_bias_mismatch(monkeypatch):
    monkeypatch.setenv("V5_REGIME_FLAT_GATE_ENABLE", "1")
    monkeypatch.setenv("V5_REQUIRE_BTC_TREND", "1")
    monkeypatch.setenv("V5_REQUIRE_SYMBOL_ALIGN", "1")
    monkeypatch.setenv("V5_BLOCK_COUNTER_TREND", "0")
    ok, reason = oq.check_regime_gate(
        3.0, tier="A", side="LONG", btc_bias="LONG", symbol_bias="SHORT"
    )
    assert ok is False
    assert "SymbolBiasMismatch" in reason


def test_symbol_flat_blocked_when_align_required(monkeypatch):
    monkeypatch.setenv("V5_REGIME_FLAT_GATE_ENABLE", "1")
    monkeypatch.setenv("V5_REQUIRE_BTC_TREND", "1")
    monkeypatch.setenv("V5_REQUIRE_SYMBOL_ALIGN", "1")
    monkeypatch.setenv("V5_BLOCK_COUNTER_TREND", "1")
    monkeypatch.setenv("V5_FLAT_ALLOW_TIER_S", "1")
    ok, reason = oq.check_regime_gate(
        2.4, tier="A", side="LONG", btc_bias="BULLISH", symbol_bias="FLAT"
    )
    assert ok is False
    assert "SymbolTrendRequired" in reason


def test_bullish_vocab_counter_trend_blocked(monkeypatch):
    monkeypatch.setenv("V5_REGIME_FLAT_GATE_ENABLE", "1")
    monkeypatch.setenv("V5_REQUIRE_BTC_TREND", "1")
    monkeypatch.setenv("V5_BLOCK_COUNTER_TREND", "1")
    monkeypatch.setenv("V5_REQUIRE_SYMBOL_ALIGN", "0")
    ok, reason = oq.check_regime_gate(
        6.0, tier="S", side="SHORT", btc_bias="BULLISH", symbol_bias="BEARISH"
    )
    assert ok is False
    assert "CounterTrendBlocked" in reason


def test_evaluate_trend_open_quality_omega_floor(monkeypatch):
    monkeypatch.setenv("V5_TREND_MIN_OMEGA", "2.0")
    monkeypatch.setenv("V5_OPEN_MAX_OMEGA", "8")
    monkeypatch.setenv("V5_SL_COOLDOWN_ENABLE", "0")
    monkeypatch.setenv("V5_REGIME_FLAT_GATE_ENABLE", "0")
    ok, _ = oq.evaluate_trend_open_quality(
        2.5, symbol="OPUSDT", side="LONG", btc_bias="LONG", symbol_bias="LONG"
    )
    assert ok is True
    ok2, reason2 = oq.evaluate_trend_open_quality(
        1.2, symbol="OPUSDT", side="LONG", btc_bias="LONG", symbol_bias="LONG"
    )
    assert ok2 is False
    assert "TrendOmegaTooLow" in reason2


def test_confirmed_major_trend_uses_low_omega_for_probe_sizing_not_veto(monkeypatch):
    monkeypatch.setenv("V5_TREND_MIN_OMEGA", "1.5")
    monkeypatch.delenv("V5_FAST_PROBE_MIN_OMEGA", raising=False)

    assert oq.check_trend_omega_gate(1.6, major_trend=True) == (True, "OK")
    ok_low, reason_low = oq.check_trend_omega_gate(0.8, major_trend=True)
    assert ok_low is False
    assert "TrendOmegaTooLow" in reason_low
    assert oq.check_trend_omega_gate(0.8, major_trend=False)[0] is False
    assert oq.check_trend_omega_gate(80.0, major_trend=True) == (True, "OK")


def test_mr_skips_flat_block_but_keeps_tier_b_omega(monkeypatch):
    monkeypatch.setenv("OPEN_ALLOW_TIERS", "SAB")
    monkeypatch.setenv("V5_OPEN_MIN_OMEGA", "1.0")
    monkeypatch.setenv("V5_OPEN_MIN_OMEGA_TIER_B", "1.5")
    monkeypatch.setenv("V5_OPEN_MAX_OMEGA", "25")
    monkeypatch.setenv("V5_REGIME_FLAT_GATE_ENABLE", "1")
    monkeypatch.setenv("V5_FLAT_BLOCK_TIER_B", "1")
    monkeypatch.setenv("V5_FLAT_BLOCK_ALL", "0")
    monkeypatch.setenv("V5_REQUIRE_BTC_TREND", "0")
    monkeypatch.setenv("V5_REQUIRE_SYMBOL_ALIGN", "0")
    monkeypatch.setenv("V5_BLOCK_COUNTER_TREND", "0")
    monkeypatch.setenv("V5_SL_COOLDOWN_ENABLE", "0")
    ok_flat, reason = oq.evaluate_open_quality(
        1.73, symbol="LTCUSDT", side="LONG", tier="B",
        btc_bias="FLAT", symbol_bias="FLAT",
    )
    assert ok_flat is False
    assert "FlatBlockTierB" in reason
    ok_mr, _ = oq.evaluate_open_quality(
        1.73, symbol="LTCUSDT", side="LONG", tier="B",
        btc_bias="FLAT", symbol_bias="FLAT", engine_source="MR",
    )
    assert ok_mr is True
    ok_low, r_low = oq.evaluate_open_quality(
        1.22, symbol="ORDIUSDT", side="LONG", tier="B",
        btc_bias="FLAT", symbol_bias="FLAT", engine_source="MR",
    )
    assert ok_low is False
    assert "TierBOmegaTooLow" in r_low


def test_trend_flat_is_habitat_not_veto(monkeypatch):
    monkeypatch.setenv("V5_TREND_MIN_OMEGA", "1.5")
    monkeypatch.setenv("V5_OPEN_MAX_OMEGA", "25")
    monkeypatch.setenv("V5_SL_COOLDOWN_ENABLE", "0")
    monkeypatch.setenv("V5_REGIME_FLAT_GATE_ENABLE", "1")
    monkeypatch.setenv("V5_FLAT_BLOCK_ALL", "1")
    monkeypatch.setenv("V5_REQUIRE_BTC_TREND", "0")
    monkeypatch.setenv("V5_REQUIRE_SYMBOL_ALIGN", "1")
    monkeypatch.setenv("V5_BLOCK_COUNTER_TREND", "1")
    ok, reason = oq.evaluate_trend_open_quality(
        2.1, symbol="ENAUSDT", side="LONG", btc_bias="FLAT", symbol_bias="FLAT"
    )
    assert ok is True, reason
    ok_ct, why_ct = oq.evaluate_trend_open_quality(
        2.1, symbol="ENAUSDT", side="LONG", btc_bias="SHORT", symbol_bias="LONG"
    )
    assert ok_ct is False
    assert "CounterTrend" in why_ct


def test_evaluate_trend_open_quality_sl_cooldown(monkeypatch):
    monkeypatch.setenv("V5_TREND_MIN_OMEGA", "1.5")
    monkeypatch.setenv("V5_SL_COOLDOWN_ENABLE", "1")
    monkeypatch.setenv("V5_SL_COOLDOWN_S", "3600")
    monkeypatch.setenv("V5_REGIME_FLAT_GATE_ENABLE", "0")
    oq.mark_sl_cooldown("WLDUSDT", side="LONG", reason="CAP_CULL")
    ok, reason = oq.evaluate_trend_open_quality(
        3.0, symbol="WLDUSDT", side="LONG", btc_bias="LONG", symbol_bias="LONG"
    )
    assert ok is False
    assert "SlCooldown" in reason


def test_btc_shock_watch_blocks_adverse_open(monkeypatch):
    from engine.btc_shock_reversal import (
        BtcShockReversalManager,
        BtcShockSnapshot,
        DIR_DOWN,
        DIR_UP,
        EVT_REV_DOWN,
        LEVEL_WATCH,
    )

    monkeypatch.setenv("OPEN_ALLOW_TIERS", "SA")
    monkeypatch.setenv("V5_OPEN_MIN_OMEGA", "2.0")
    monkeypatch.setenv("V5_OPEN_MAX_OMEGA", "25")
    monkeypatch.setenv("V5_FLAT_BLOCK_ALL", "0")
    monkeypatch.setenv("V5_REQUIRE_BTC_TREND", "0")
    monkeypatch.setenv("V5_REQUIRE_SYMBOL_ALIGN", "0")
    monkeypatch.setenv("V5_BLOCK_COUNTER_TREND", "0")
    monkeypatch.setenv("V5_SL_COOLDOWN_ENABLE", "0")
    mgr = BtcShockReversalManager.get()
    mgr._snap = BtcShockSnapshot(
        ts=time.time(),
        score=55.0,
        level=LEVEL_WATCH,
        event=EVT_REV_DOWN,
        shock_dir=DIR_DOWN,
        pre_dir=DIR_UP,
    )
    ok, reason = oq.evaluate_open_quality(
        3.8, symbol="SOLUSDT", side="LONG", tier="A",
        btc_bias="LONG", symbol_bias="LONG",
    )
    assert ok is False
    assert "BtcShockWatch" in reason
    ok2, _ = oq.evaluate_open_quality(
        3.8, symbol="SOLUSDT", side="SHORT", tier="A",
        btc_bias="SHORT", symbol_bias="SHORT",
    )
    assert ok2 is True


def test_btc_reversal_confirming_blocks_adverse_open(monkeypatch):
    from engine.btc_reversal import (
        DIR_DOWN,
        ST_CFM_DOWN,
        BtcReversalManager,
        BtcReversalSnapshot,
    )
    from engine.btc_shock_reversal import BtcShockReversalManager
    from engine.book_spine import BookSpineManager

    BtcShockReversalManager.reset()
    BookSpineManager.reset()
    monkeypatch.setenv("OPEN_ALLOW_TIERS", "SA")
    monkeypatch.setenv("V5_OPEN_MIN_OMEGA", "2.0")
    monkeypatch.setenv("V5_OPEN_MAX_OMEGA", "25")
    monkeypatch.setenv("V5_FLAT_BLOCK_ALL", "0")
    monkeypatch.setenv("V5_REQUIRE_BTC_TREND", "0")
    monkeypatch.setenv("V5_REQUIRE_SYMBOL_ALIGN", "0")
    monkeypatch.setenv("V5_BLOCK_COUNTER_TREND", "0")
    monkeypatch.setenv("V5_SL_COOLDOWN_ENABLE", "0")
    mgr = BtcReversalManager.get()
    mgr._snap = BtcReversalSnapshot(
        ts=time.time(),
        state=ST_CFM_DOWN, direction=DIR_DOWN, event="REVERSAL_DOWN", age_s=480.0,
        disp_mag=0.012,
    )
    ok, reason = oq.evaluate_open_quality(
        3.8, symbol="SOLUSDT", side="LONG", tier="A",
        btc_bias="LONG", symbol_bias="LONG",
    )
    assert ok is False
    assert "BtcReversalBlock" in reason
    ok2, _ = oq.evaluate_open_quality(
        3.8, symbol="SOLUSDT", side="SHORT", tier="A",
        btc_bias="SHORT", symbol_bias="SHORT",
    )
    assert ok2 is True
    BtcReversalManager.reset()


def test_book_spine_clear_blocks_counter_open(monkeypatch):
    from engine.book_spine import (
        DIR_UP,
        ST_CLEAR_UP,
        BookSpineManager,
        BookSpineSnapshot,
    )

    monkeypatch.setenv("OPEN_ALLOW_TIERS", "SA")
    monkeypatch.setenv("V5_OPEN_MIN_OMEGA", "2.0")
    monkeypatch.setenv("V5_OPEN_MAX_OMEGA", "25")
    monkeypatch.setenv("V5_FLAT_BLOCK_ALL", "0")
    monkeypatch.setenv("V5_REQUIRE_BTC_TREND", "0")
    monkeypatch.setenv("V5_REQUIRE_SYMBOL_ALIGN", "0")
    monkeypatch.setenv("V5_BLOCK_COUNTER_TREND", "0")
    monkeypatch.setenv("V5_SL_COOLDOWN_ENABLE", "0")
    mgr = BookSpineManager.get()
    mgr._snap = BookSpineSnapshot(
        ts=time.time(),
        state=ST_CLEAR_UP, direction=DIR_UP, strength="CLEAR", age_s=1200.0, confidence=74.0,
    )
    ok, reason = oq.evaluate_open_quality(
        3.8, symbol="SOLUSDT", side="SHORT", tier="A",
        btc_bias="SHORT", symbol_bias="SHORT",
    )
    assert ok is False
    assert "BookSpineBlock" in reason
    ok2, _ = oq.evaluate_open_quality(
        3.8, symbol="LTCUSDT", side="LONG", tier="A",
        btc_bias="LONG", symbol_bias="LONG",
    )
    assert ok2 is True


def test_risk_off_blocks_counter_long_allows_aligned_short(monkeypatch):
    monkeypatch.setenv("V5_RISK_OFF_BLOCK_COUNTER", "1")
    monkeypatch.setenv("V5_SL_COOLDOWN_ENABLE", "0")
    monkeypatch.setenv("V5_OPEN_MIN_OMEGA", "1.5")
    monkeypatch.setenv("V5_OPEN_MIN_OMEGA_COUNTER_TREND", "3.0")
    monkeypatch.setenv("V5_BLOCK_COUNTER_TREND", "0")
    monkeypatch.setenv("V5_REQUIRE_BTC_TREND", "0")
    monkeypatch.setenv("V5_REQUIRE_SYMBOL_ALIGN", "0")
    monkeypatch.setenv("V5_FLAT_BLOCK_ALL", "0")
    monkeypatch.setenv("OPEN_ALLOW_TIERS", "SA")
    monkeypatch.setattr(oq, "confirmed_counter_side", lambda: "LONG")
    monkeypatch.setattr(oq, "_live_breadth_state", lambda: "RISK_OFF")
    monkeypatch.setattr(oq, "_live_directional_bias", lambda: "WEAK_DOWN")
    monkeypatch.setattr(oq, "oscillating_trend_block_counter_enabled", lambda: False)
    ok_l, why_l = oq.check_counter_open_risk_off(side="LONG")
    assert ok_l is False
    assert "RiskOffBlockCounter" in why_l
    ok_s, why_s = oq.check_counter_open_risk_off(side="SHORT")
    assert ok_s is True, why_s
    ok_q, reason = oq.evaluate_open_quality(
        4.0, symbol="LINKUSDT", side="LONG", tier="A",
        btc_bias="SHORT", symbol_bias="LONG", engine_source="MR",
    )
    assert ok_q is False
    assert "RiskOffBlockCounter" in reason


def test_reversal_side_keeps_the_normal_omega_floor(monkeypatch):
    monkeypatch.setenv("V5_REGIME_FLAT_GATE_ENABLE", "1")
    monkeypatch.setenv("V5_REQUIRE_BTC_TREND", "0")
    monkeypatch.setenv("V5_REQUIRE_SYMBOL_ALIGN", "0")
    monkeypatch.setenv("V5_BLOCK_COUNTER_TREND", "0")
    monkeypatch.setenv("V5_OPEN_MIN_OMEGA_COUNTER_TREND", "3.0")
    monkeypatch.setenv("V5_OPEN_MIN_OMEGA_FLAT", "2.5")
    monkeypatch.setattr(oq, "reversal_open_side", lambda: "")
    blocked, why = oq.check_regime_gate(
        2.0, tier="A", side="LONG", btc_bias="SHORT", symbol_bias="LONG",
        engine_source="MR",
    )
    assert blocked is False
    assert "CounterTrendOmegaTooLow" in why
    monkeypatch.setattr(oq, "reversal_open_side", lambda: "LONG")
    ok, why_ok = oq.check_regime_gate(
        2.0, tier="A", side="LONG", btc_bias="SHORT", symbol_bias="LONG",
        engine_source="MR",
    )
    assert ok is True, why_ok
    monkeypatch.setattr(oq, "reversal_open_side", lambda: "SHORT")
    ok_s, why_s = oq.check_regime_gate(
        2.0, tier="A", side="SHORT", btc_bias="LONG", symbol_bias="SHORT",
        engine_source="MR",
    )
    assert ok_s is True, why_s
    still, why_still = oq.check_regime_gate(
        2.0, tier="A", side="LONG", btc_bias="SHORT", symbol_bias="LONG",
        engine_source="MR",
    )
    assert still is False
    assert "CounterTrendOmegaTooLow" in why_still


def test_reversal_side_is_not_counted_as_counter(monkeypatch):
    import engine.orthogonal.directional_guard as dg

    monkeypatch.setattr(oq, "_live_directional_bias", lambda: "NONE")
    monkeypatch.setattr(dg, "counter_to_lean_side", lambda snap=None: "LONG")
    monkeypatch.setattr(oq, "reversal_open_side", lambda: "LONG")
    assert oq.confirmed_counter_side() == ""
    ok, why = oq.check_weak_bias_counter_cap("LONG", counter_open_n=3)
    assert ok is True, why
    monkeypatch.setattr(oq, "reversal_open_side", lambda: "")
    monkeypatch.setenv("V5_WEAK_BIAS_COUNTER_MAX", "0")
    monkeypatch.setenv("V5_OSCILLATING_TREND_BLOCK_COUNTER", "0")
    assert oq.confirmed_counter_side() == "LONG"
    blocked, why_b = oq.check_weak_bias_counter_cap("LONG", counter_open_n=0)
    assert blocked is False
    assert "CounterCap" in why_b


def test_reversal_reason_names_the_normal_side():
    from types import SimpleNamespace

    import engine.orthogonal.directional_guard as dg

    def snap(reason: str):
        return SimpleNamespace(block_reason=reason)

    cases = (
        ("IMPULSE_4H_REVERSAL(stalled=DOWN,24h=-0.02,4h=0.001)", "LONG"),
        ("ENGINE_4H_REVERSAL(no_bias,stalled=UP,24h=0.02)", "SHORT"),
        ("MR_PREMISE_WEAK(PROPAGATION_24H_DOWN)", ""),
        ("IMPULSE_NEW_TREND_UP(24h=-0.02,4h=0.01)", ""),
    )
    for reason, side in cases:
        dg_snap = snap(reason)
        orig = dg.last_directional_guard
        dg.last_directional_guard = lambda s=dg_snap: s
        try:
            assert oq.reversal_open_side() == side
        finally:
            dg.last_directional_guard = orig
