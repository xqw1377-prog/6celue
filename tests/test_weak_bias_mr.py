"""WEAK_BIAS_MR_HANDOVER_V1: weak direction stays MR; CLEAR/STRONG owns TREND."""
from __future__ import annotations

from engine.live import open_quality as oq
from engine.orthogonal.constants import BIAS_WEAK_DOWN
from engine.orthogonal.constants import BREADTH_RISK_OFF, PHASE_CONFIRMED, SRC_SLOW
from engine.orthogonal.market_breadth import MarketBreadthState
from engine.orthogonal.portfolio_regime import (
    CoinDistribution,
    _range_weak_bias,
    _weak_bias_from_dist,
)


def test_nine_down_fourteen_none_is_not_weak_down():
    dist = CoinDistribution(n_up=0, n_down=9, n_none=14, n_unknown=0)
    assert _weak_bias_from_dist(dist) == "NONE"


def test_eighteen_up_is_weak_up():
    dist = CoinDistribution(n_up=18, n_down=0, n_none=5, n_unknown=0)
    assert _weak_bias_from_dist(dist) == "WEAK_UP"


def test_range_bias_follows_confirmed_risk_off_not_stale_coin_trend_up():
    dist = CoinDistribution(n_up=19, n_down=0, n_none=4, n_unknown=0)
    assert _weak_bias_from_dist(dist) == "WEAK_UP"
    breadth = MarketBreadthState(
        state=BREADTH_RISK_OFF,
        confirmation_source=SRC_SLOW,
        confirmation_phase=PHASE_CONFIRMED,
        n_votes=23,
        n_up=1,
        n_down=19,
        n_neutral=3,
        median_ret=-0.018,
    )
    assert _range_weak_bias(dist, breadth) == "WEAK_DOWN"


def test_p0_lean_down_overrides_weak_up_omega(monkeypatch):
    """24h P0 偏空 must not let 4h WEAK_UP cheapen longs / tax shorts."""
    monkeypatch.setenv("V5_OSCILLATING_TREND_BLOCK_COUNTER", "0")
    monkeypatch.setenv("V5_P0_DIRECTIONAL_GUARD", "1")
    monkeypatch.setenv("V5_OPEN_MIN_OMEGA", "1.5")
    monkeypatch.setenv("V5_OPEN_MIN_OMEGA_COUNTER_TREND", "3.0")
    monkeypatch.setenv("V5_WEAK_BIAS_ALIGN_OMEGA_DELTA", "0.15")
    from engine.orthogonal.constants import BIAS_WEAK_UP
    from engine.orthogonal.directional_guard import (
        GUARD_OFF,
        DirectionalGuardManager,
        GuardSnapshot,
    )

    class _Dec:
        directional_bias = BIAS_WEAK_UP

    import engine.orthogonal.runtime as rt
    monkeypatch.setattr(rt, "last_portfolio_decision", lambda: _Dec())
    mgr = DirectionalGuardManager.get()
    mgr._last = GuardSnapshot(
        guard_state=GUARD_OFF,
        mr_lean="DOWN",
        blocked_side="LONG",
        mr_long_permission="DENY",
        mr_short_permission="ALLOW",
    )
    ok_l, why_l = oq.check_directional_bias_omega_gate(2.2, side="LONG")
    assert ok_l is False
    assert "P0RangeDisagreeCounterOmegaTooLow" in why_l
    ok_l2, _ = oq.check_directional_bias_omega_gate(3.6, side="LONG")
    assert ok_l2 is True
    ok_s, why_s = oq.check_directional_bias_omega_gate(1.40, side="SHORT")
    assert ok_s is False
    assert "P0RangeDisagreeOmegaTooLow" in why_s
    ok_s2, _ = oq.check_directional_bias_omega_gate(2.6, side="SHORT")
    assert ok_s2 is True
    DirectionalGuardManager.reset()


def test_p0_lean_agrees_with_weak_down_keeps_short_discount(monkeypatch):
    monkeypatch.setenv("V5_OSCILLATING_TREND_BLOCK_COUNTER", "0")
    monkeypatch.setenv("V5_P0_DIRECTIONAL_GUARD", "1")
    monkeypatch.setenv("V5_OPEN_MIN_OMEGA", "1.5")
    monkeypatch.setenv("V5_OPEN_MIN_OMEGA_COUNTER_TREND", "3.0")
    monkeypatch.setenv("V5_WEAK_BIAS_ALIGN_OMEGA_DELTA", "0.15")
    from engine.orthogonal.constants import BIAS_WEAK_DOWN
    from engine.orthogonal.directional_guard import (
        GUARD_OFF,
        DirectionalGuardManager,
        GuardSnapshot,
    )

    class _Dec:
        directional_bias = BIAS_WEAK_DOWN

    import engine.orthogonal.runtime as rt
    monkeypatch.setattr(rt, "last_portfolio_decision", lambda: _Dec())
    mgr = DirectionalGuardManager.get()
    mgr._last = GuardSnapshot(
        guard_state=GUARD_OFF,
        mr_lean="DOWN",
        blocked_side="LONG",
        mr_short_permission="ALLOW",
    )
    ok_s, _ = oq.check_directional_bias_omega_gate(1.40, side="SHORT")
    assert ok_s is True
    ok_l, why_l = oq.check_directional_bias_omega_gate(2.2, side="LONG")
    assert ok_l is False
    assert "LeanCounterOmegaTooLow" in why_l
    DirectionalGuardManager.reset()


def test_weak_down_long_pays_omega_short_gets_small_discount(monkeypatch):
    monkeypatch.setenv("V5_OSCILLATING_TREND_BLOCK_COUNTER", "0")
    monkeypatch.setenv("V5_P0_DIRECTIONAL_GUARD", "0")
    monkeypatch.setenv("V5_OPEN_MIN_OMEGA", "1.5")
    monkeypatch.setenv("V5_OPEN_MIN_OMEGA_COUNTER_TREND", "3.0")
    monkeypatch.setenv("V5_WEAK_BIAS_ALIGN_OMEGA_DELTA", "0.15")

    class _Dec:
        directional_bias = BIAS_WEAK_DOWN

    import engine.orthogonal.runtime as rt
    monkeypatch.setattr(rt, "last_portfolio_decision", lambda: _Dec())
    ok_l, why = oq.check_directional_bias_omega_gate(2.2, side="LONG")
    assert ok_l is False
    assert "WeakBiasCounterOmegaTooLow" in why
    ok_l2, _ = oq.check_directional_bias_omega_gate(3.1, side="LONG")
    assert ok_l2 is True
    ok_s, _ = oq.check_directional_bias_omega_gate(1.40, side="SHORT")
    assert ok_s is True
    ok_s2, why_s = oq.check_directional_bias_omega_gate(1.20, side="SHORT")
    assert ok_s2 is False
    assert "WeakBiasAlignOmegaTooLow" in why_s


def test_weak_bias_does_not_hard_block_counter_btc(monkeypatch):
    monkeypatch.setenv("V5_OSCILLATING_TREND_BLOCK_COUNTER", "0")
    monkeypatch.setenv("V5_P0_DIRECTIONAL_GUARD", "0")
    monkeypatch.setenv("V5_REGIME_FLAT_GATE_ENABLE", "1")
    monkeypatch.setenv("V5_BLOCK_COUNTER_TREND", "1")
    monkeypatch.setenv("V5_REQUIRE_SYMBOL_ALIGN", "0")
    monkeypatch.setenv("V5_REQUIRE_BTC_TREND", "0")

    class _Dec:
        directional_bias = BIAS_WEAK_DOWN

    import engine.orthogonal.runtime as rt
    monkeypatch.setattr(rt, "last_portfolio_decision", lambda: _Dec())
    ok, _ = oq.check_regime_gate(
        6.0, tier="S", side="LONG", btc_bias="SHORT", symbol_bias="LONG",
    )
    assert ok is True


def test_weak_align_omega_discount_reaches_evaluate_open_quality(monkeypatch):
    """With-bias −0.15 must apply on the full open chain, not only the inner gate."""
    monkeypatch.setenv("V5_OSCILLATING_TREND_BLOCK_COUNTER", "0")
    from engine.book_spine import BookSpineManager
    from engine.btc_shock_reversal import BtcShockReversalManager
    from engine.engine_handover import EngineHandoverManager, HandoverSnapshot

    monkeypatch.setenv("OPEN_ALLOW_TIERS", "SA")
    monkeypatch.setenv("V5_OPEN_MIN_OMEGA", "1.5")
    monkeypatch.setenv("V5_OPEN_MAX_OMEGA", "25")
    monkeypatch.setenv("V5_OPEN_MIN_OMEGA_COUNTER_TREND", "3.0")
    monkeypatch.setenv("V5_WEAK_BIAS_ALIGN_OMEGA_DELTA", "0.15")
    monkeypatch.setenv("V5_FLAT_BLOCK_ALL", "0")
    monkeypatch.setenv("V5_REQUIRE_BTC_TREND", "0")
    monkeypatch.setenv("V5_REQUIRE_SYMBOL_ALIGN", "0")
    monkeypatch.setenv("V5_BLOCK_COUNTER_TREND", "1")
    monkeypatch.setenv("V5_SL_COOLDOWN_ENABLE", "0")
    monkeypatch.setenv("V5_BTC_MOMENTUM_GATE_ENABLE", "0")
    monkeypatch.setenv("V5_CN_BREADTH_ENABLE", "0")
    monkeypatch.setenv("V5_P0_DIRECTIONAL_GUARD", "0")
    monkeypatch.setenv("V5_REGIME_FLAT_GATE_ENABLE", "1")

    EngineHandoverManager.reset()
    EngineHandoverManager.get()._snap = HandoverSnapshot(facts_fresh=True, regime="RANGE")
    BtcShockReversalManager.reset()
    BookSpineManager.reset()

    class _Dec:
        directional_bias = BIAS_WEAK_DOWN

    import engine.orthogonal.runtime as rt
    monkeypatch.setattr(rt, "last_portfolio_decision", lambda: _Dec())

    assert oq.check_omega_gate(1.40)[0] is False
    assert oq.check_omega_gate(1.40, side="SHORT")[0] is True
    ok, why = oq.evaluate_open_quality(
        1.40, symbol="LTCUSDT", side="SHORT", tier="A",
        btc_bias="SHORT", symbol_bias="SHORT", engine_source="MR",
    )
    assert ok is True, why
    ok_ct, why_ct = oq.evaluate_open_quality(
        2.2, symbol="LTCUSDT", side="LONG", tier="A",
        btc_bias="LONG", symbol_bias="LONG", engine_source="MR",
    )
    assert ok_ct is False
    assert "WeakBiasCounterOmegaTooLow" in why_ct

    EngineHandoverManager.reset()
    BtcShockReversalManager.reset()
    BookSpineManager.reset()


def test_dashboard_weak_down_is_range_mr_not_trend_short(monkeypatch):
    import dashboard.engine_status as es
    from dashboard.engine_status import build_engine_status_view, header_engine_chip_html

    monkeypatch.setattr(es, "load_p0_directional_guard", lambda: {})

    v = build_engine_status_view(
        {},
        portfolio={
            "portfolio_engine": "MR",
            "portfolio_regime": "RANGE",
            "directional_bias": "WEAK_DOWN",
        },
    )
    assert v.engine == "MR"
    assert v.engine_label == "震荡偏空"
    assert "趋势" not in header_engine_chip_html(v)
    assert "震荡偏空" in header_engine_chip_html(v)


def test_dashboard_prefers_portfolio_weak_down_over_stale_decision(monkeypatch):
    import dashboard.engine_status as es
    from dashboard.engine_status import build_engine_status_view, header_engine_chip_html

    monkeypatch.setattr(es, "load_p0_directional_guard", lambda: {})

    v = build_engine_status_view(
        {"state": "MR_ACTIVE", "engine": "MR", "directional_bias": "WEAK_UP"},
        portfolio={
            "portfolio_engine": "MR",
            "portfolio_regime": "RANGE",
            "directional_bias": "WEAK_DOWN",
        },
    )
    assert v.engine == "MR"
    assert v.engine_label == "震荡偏空"
    assert "震荡偏空" in header_engine_chip_html(v)


def test_dashboard_prefers_portfolio_weak_up_over_stale_decision(monkeypatch):
    import dashboard.engine_status as es
    from dashboard.engine_status import build_engine_status_view, header_engine_chip_html

    monkeypatch.setattr(es, "load_p0_directional_guard", lambda: {})

    v = build_engine_status_view(
        {"state": "MR_ACTIVE", "engine": "MR", "directional_bias": "WEAK_DOWN"},
        portfolio={
            "portfolio_engine": "MR",
            "portfolio_regime": "RANGE",
            "directional_bias": "WEAK_UP",
        },
    )
    assert v.engine == "MR"
    assert v.engine_label == "震荡偏多"
    assert "震荡偏多" in header_engine_chip_html(v)


def test_weak_counter_cap_blocks_second_not_aligned(monkeypatch):
    from engine.orthogonal.constants import BIAS_NONE, BIAS_WEAK_DOWN, BIAS_WEAK_UP

    import engine.orthogonal.runtime as rt

    class _Dec:
        directional_bias = BIAS_WEAK_DOWN

    monkeypatch.setattr(rt, "last_portfolio_decision", lambda: _Dec())
    monkeypatch.setenv("V5_OSCILLATING_TREND_BLOCK_COUNTER", "0")
    monkeypatch.setenv("V5_WEAK_BIAS_COUNTER_MAX", "1")
    assert oq.weak_bias_counter_side() == "LONG"
    ok, why = oq.check_weak_bias_counter_cap("LONG", counter_open_n=1)
    assert ok is False
    assert "WeakBiasCounterCap(LONG=1>=1,WEAK_DOWN)" in why
    ok0, _ = oq.check_weak_bias_counter_cap("LONG", counter_open_n=0)
    assert ok0 is True
    ok_s, _ = oq.check_weak_bias_counter_cap("SHORT", counter_open_n=4)
    assert ok_s is True

    class _Up:
        directional_bias = BIAS_WEAK_UP

    monkeypatch.setattr(rt, "last_portfolio_decision", lambda: _Up())
    assert oq.weak_bias_counter_side() == "SHORT"
    ok_sh, why_up = oq.check_weak_bias_counter_cap("SHORT", counter_open_n=1)
    assert ok_sh is False
    assert "WEAK_UP" in why_up
    ok_l, _ = oq.check_weak_bias_counter_cap("LONG", counter_open_n=4)
    assert ok_l is True

    class _None:
        directional_bias = BIAS_NONE

    monkeypatch.setattr(rt, "last_portfolio_decision", lambda: _None())
    assert oq.weak_bias_counter_side() == ""
    ok_n, _ = oq.check_weak_bias_counter_cap("LONG", counter_open_n=3)
    assert ok_n is True
    assert oq.max_weak_bias_counter_positions() == 1
    monkeypatch.setenv("V5_WEAK_BIAS_COUNTER_MAX", "0")
    assert oq.max_weak_bias_counter_positions() == 0


def test_oscillating_trend_blocks_counter_slot_default(monkeypatch):
    from engine.orthogonal.constants import BIAS_WEAK_DOWN

    import engine.orthogonal.runtime as rt

    class _Dec:
        directional_bias = BIAS_WEAK_DOWN

    monkeypatch.setattr(rt, "last_portfolio_decision", lambda: _Dec())
    ok, why = oq.check_oscillating_trend_counter_open("LONG")
    assert ok is False
    assert "OscillatingTrendCounterBlock" in why
    ok_s, _ = oq.check_oscillating_trend_counter_open("SHORT")
    assert ok_s is True
    assert oq.max_weak_bias_counter_positions() == 0
