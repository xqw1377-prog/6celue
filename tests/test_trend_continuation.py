"""Trend continuation: Breakout → Pullback → Continuation."""

from __future__ import annotations

from engine.trend_continuation_engine import (
    STAGE_BREAKOUT,
    STAGE_PULLBACK,
    TrendContinuationEngine,
    resolve_effective_trend_context,
)


def test_long_breakout_pullback_continuation():
    eng = TrendContinuationEngine()
    # Strong up: price above emas
    ema50, ema200, atr = 100.0, 98.0, 1.0

    st, sig = eng.on_bar(
        regime="STRONG_UP", bar_idx=1,
        open_=101, high=102, low=100.5, close=101.5,
        ema50=ema50, ema200=ema200, atr=atr, vol_ratio=1.2,
        htf_ema20=ema50, htf_ema50=ema50, htf_atr=atr,
    )
    assert sig is None
    assert st.stage == STAGE_BREAKOUT

    # Pullback toward ema50
    st, sig = eng.on_bar(
        regime="STRONG_UP", bar_idx=2,
        open_=101.2, high=101.3, low=99.5, close=99.8,
        ema50=ema50, ema200=ema200, atr=atr, vol_ratio=1.0,
        htf_ema20=ema50, htf_ema50=ema50, htf_atr=atr,
    )
    assert sig is None
    assert st.stage == STAGE_PULLBACK

    # Continuation resume
    st, sig = eng.on_bar(
        regime="STRONG_UP", bar_idx=3,
        open_=100.2, high=102.0, low=100.0, close=101.6,
        ema50=ema50, ema200=ema200, atr=atr, vol_ratio=1.1,
        htf_ema20=ema50, htf_ema50=ema50, htf_atr=atr,
    )
    assert sig is not None
    assert sig.side == "LONG"
    assert "CONTINUATION_LONG" in sig.reason
    assert sig.stop_loss < sig.entry_price


def test_regime_exit_resets():
    eng = TrendContinuationEngine()
    eng.on_bar(
        regime="STRONG_UP", bar_idx=1,
        open_=101, high=102, low=100.5, close=101.5,
        ema50=100.0, ema200=98.0, atr=1.0, vol_ratio=1.2,
        htf_ema20=100.0, htf_ema50=100.0, htf_atr=1.0,
    )
    st, sig = eng.on_bar(
        regime="RANGE", bar_idx=2,
        open_=101, high=101.2, low=100.8, close=101.0,
        ema50=100.0, ema200=98.0, atr=1.0, vol_ratio=1.0,
    )
    assert sig is None
    assert st.stage == "IDLE"


def test_no_chase_on_breakout_bar():
    eng = TrendContinuationEngine()
    st, sig = eng.on_bar(
        regime="STRONG_DOWN", bar_idx=1,
        open_=99, high=99.5, low=97.5, close=98.0,
        ema50=100.0, ema200=102.0, atr=1.0, vol_ratio=1.2,
        htf_ema20=100.0, htf_ema50=100.0, htf_atr=1.0,
    )
    assert sig is None
    assert st.stage == STAGE_BREAKOUT


def _fire_long(eng, start=1):
    ema50, ema200, atr = 100.0, 98.0, 1.0
    eng.on_bar(regime="STRONG_UP", bar_idx=start, open_=101, high=102, low=100.5, close=101.5,
               ema50=ema50, ema200=ema200, atr=atr, vol_ratio=1.2,
               htf_ema20=ema50, htf_ema50=ema50, htf_atr=atr)
    eng.on_bar(regime="STRONG_UP", bar_idx=start + 1, open_=101.2, high=101.3, low=99.5, close=99.8,
               ema50=ema50, ema200=ema200, atr=atr, vol_ratio=1.0,
               htf_ema20=ema50, htf_ema50=ema50, htf_atr=atr)
    return eng.on_bar(regime="STRONG_UP", bar_idx=start + 2, open_=100.2, high=102.0, low=100.0, close=101.6,
                      ema50=ema50, ema200=ema200, atr=atr, vol_ratio=1.1,
                      htf_ema20=ema50, htf_ema50=ema50, htf_atr=atr)


def test_one_trade_per_strong_residency():
    eng = TrendContinuationEngine()
    st, sig = _fire_long(eng, 1)
    assert sig is not None
    # still STRONG: cannot re-open even after many bars
    st2, sig2 = _fire_long(eng, 40)
    assert sig2 is None
    assert "spent" in (st2.last_reason or "")
    # leave STRONG then re-enter: new residency
    eng.on_bar(regime="RANGE", bar_idx=80, open_=100, high=100.2, low=99.8, close=100.0,
               ema50=100.0, ema200=98.0, atr=1.0, vol_ratio=1.0,
               htf_ema20=100.0, htf_ema50=100.0, htf_atr=1.0)
    st3, sig3 = _fire_long(eng, 90)
    assert sig3 is not None


def test_alt_requires_btc_alignment():
    eng = TrendContinuationEngine()
    ema50, ema200, atr = 100.0, 98.0, 1.0
    st, sig = eng.on_bar(
        regime="STRONG_UP", bar_idx=1,
        open_=101, high=102, low=100.5, close=101.5,
        ema50=ema50, ema200=ema200, atr=atr, vol_ratio=1.2,
        htf_ema20=ema50, htf_ema50=ema50, htf_atr=atr,
        btc_bias="FLAT", symbol="ETHUSDT",
    )
    assert sig is None
    assert "btc_not_aligned" in (st.last_reason or "")


def test_portfolio_trend_bridges_eligible_symbol_and_flat_btc():
    regime, bias = resolve_effective_trend_context(
        router_regime="RANGE",
        btc_bias="FLAT",
        portfolio_engine="TREND",
        portfolio_direction="LONG",
        permission_engine="TREND",
        permission_direction="LONG",
        permission_gate="PASS",
    )
    assert regime == "STRONG_UP"
    assert bias == "LONG"


def test_portfolio_trend_probe_only_still_bridges_flat_btc():
    regime, bias = resolve_effective_trend_context(
        router_regime="RANGE",
        btc_bias="FLAT",
        portfolio_engine="TREND",
        portfolio_direction="LONG",
        permission_engine="TREND",
        permission_direction="LONG",
        permission_gate="PROBE_ONLY",
    )
    assert regime == "STRONG_UP"
    assert bias == "LONG"


def test_portfolio_trend_does_not_bypass_block_or_opposite_btc():
    blocked = resolve_effective_trend_context(
        router_regime="RANGE",
        btc_bias="FLAT",
        portfolio_engine="TREND",
        portfolio_direction="LONG",
        permission_engine="TREND",
        permission_direction="LONG",
        permission_gate="BLOCK",
    )
    opposite = resolve_effective_trend_context(
        router_regime="RANGE",
        btc_bias="SHORT",
        portfolio_engine="TREND",
        portfolio_direction="LONG",
        permission_engine="TREND",
        permission_direction="LONG",
        permission_gate="PASS",
    )
    assert blocked == ("RANGE", "FLAT")
    assert opposite == ("STRONG_UP", "SHORT")


def test_omega_reject_does_not_burn_residency():
    eng = TrendContinuationEngine()
    st, sig = _fire_long(eng, 1)
    assert sig is not None
    assert eng._spent_residency is True
    eng.release_unfilled(reason="omega_reject")
    assert eng._spent_residency is False
    ema50, ema200, atr = 100.0, 98.0, 1.0
    st2, sig2 = eng.on_bar(
        regime="STRONG_UP", bar_idx=20,
        open_=100.2, high=102.0, low=100.0, close=101.6,
        ema50=ema50, ema200=ema200, atr=atr, vol_ratio=1.1,
        htf_ema20=ema50, htf_ema50=ema50, htf_atr=atr,
    )
    assert sig2 is not None

def test_late_entry_after_4h_thrust_without_pullback(monkeypatch):
    monkeypatch.setenv("V5_TREND_LATE_BARS", "3")
    monkeypatch.setenv("V5_TREND_PB_ATR", "2.0")
    eng = TrendContinuationEngine()
    ema50, ema200, atr = 100.0, 98.0, 1.0
    st, sig = eng.on_bar(
        regime="STRONG_UP", bar_idx=1,
        open_=101, high=104, low=101, close=103.5,
        ema50=ema50, ema200=ema200, atr=atr, vol_ratio=1.2,
        htf_ema20=100.0, htf_ema50=99.0, htf_atr=2.0,
    )
    assert sig is None
    assert st.stage == STAGE_BREAKOUT
    # stay extended above 4H EMA, no pullback
    for i in range(2, 5):
        st, sig = eng.on_bar(
            regime="STRONG_UP", bar_idx=i,
            open_=104, high=106, low=103.8, close=105.0,
            ema50=ema50, ema200=ema200, atr=atr, vol_ratio=1.1,
            htf_ema20=100.0, htf_ema50=99.0, htf_atr=2.0,
        )
    assert sig is not None
    assert "late_hold" in sig.reason


def test_seed_replays_structure_without_firing_or_burning():
    eng = TrendContinuationEngine()
    ema50, ema200, atr = 100.0, 98.0, 1.0
    st, sig = eng.on_bar(
        regime="STRONG_UP", bar_idx=1,
        open_=101, high=102, low=100.5, close=101.5,
        ema50=ema50, ema200=ema200, atr=atr, vol_ratio=1.2,
        htf_ema20=ema50, htf_ema50=ema50, htf_atr=atr,
        btc_bias="FLAT", symbol="ETHUSDT", seed=True,
    )
    assert sig is None
    assert st.stage == STAGE_BREAKOUT
    st, sig = eng.on_bar(
        regime="STRONG_UP", bar_idx=2,
        open_=101.2, high=101.3, low=99.5, close=99.8,
        ema50=ema50, ema200=ema200, atr=atr, vol_ratio=1.0,
        htf_ema20=ema50, htf_ema50=ema50, htf_atr=atr,
        btc_bias="FLAT", symbol="ETHUSDT", seed=True,
    )
    assert sig is None
    assert st.stage == STAGE_PULLBACK
    st, sig = eng.on_bar(
        regime="STRONG_UP", bar_idx=3,
        open_=100.2, high=102.0, low=100.0, close=101.6,
        ema50=ema50, ema200=ema200, atr=atr, vol_ratio=1.1,
        htf_ema20=ema50, htf_ema50=ema50, htf_atr=atr,
        btc_bias="FLAT", symbol="ETHUSDT", seed=True,
    )
    assert sig is None
    assert st.stage == STAGE_PULLBACK
    assert eng._spent_residency is False
    assert st.last_reason == "seed_ready"


def test_seed_late_ready_does_not_spend_residency(monkeypatch):
    monkeypatch.setenv("V5_TREND_LATE_BARS", "3")
    monkeypatch.setenv("V5_TREND_PB_ATR", "2.0")
    eng = TrendContinuationEngine()
    ema50, ema200, atr = 100.0, 98.0, 1.0
    for i in range(1, 5):
        st, sig = eng.on_bar(
            regime="STRONG_UP", bar_idx=i,
            open_=104, high=106, low=103.8, close=105.0,
            ema50=ema50, ema200=ema200, atr=atr, vol_ratio=1.2,
            htf_ema20=100.0, htf_ema50=99.0, htf_atr=2.0,
            seed=True,
        )
    assert sig is None
    assert st.stage == STAGE_BREAKOUT
    assert eng._spent_residency is False
    assert st.last_reason == "seed_late_ready"

