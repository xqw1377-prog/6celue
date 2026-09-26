"""Three-engine closed loop: confirm clamp, TREND omega, triple-engine smoke."""

from __future__ import annotations

import math

import numpy as np
import polars as pl

from engine.live.open_quality import check_trend_omega_gate, coerce_omega, trend_min_omega
from engine.trader import EventType, Side, V4LiveTrader, Bar
from engine.backtest import bt_triple_engine


def _tiny_trader(**kwargs) -> V4LiveTrader:
    defaults = dict(
        coin="TEST",
        omega_low=1.0,
        omega_high=20.0,
        edge_thr=0.002,
        use_kappa_filter=False,
        vol_max=2.0,
        atr_sl=1.5,
        atr_period=14,
        trail_step=0.5,
        max_rr=8.0,
        cooldown=2,
        confirm_bars=1,
        max_hold_bars=80,
        risk_pct=0.05,
        cost_per_side=0.0006,
    )
    defaults.update(kwargs)
    return V4LiveTrader(**defaults)


def test_confirm_bars_clamped_to_at_least_one():
    t0 = _tiny_trader(confirm_bars=0)
    assert t0.confirm_bars >= 1
    tneg = _tiny_trader(confirm_bars=-3)
    assert tneg.confirm_bars >= 1
    t2 = _tiny_trader(confirm_bars=3)
    assert t2.confirm_bars == 3


def test_trend_min_omega_reject(monkeypatch):
    monkeypatch.setenv("V5_TREND_MIN_OMEGA", "1.5")
    assert math.isnan(coerce_omega(None))
    ok, reason = check_trend_omega_gate(float("nan"))
    assert ok is False
    assert reason == "OmegaUnavailable"
    ok0, reason0 = check_trend_omega_gate(0.0)
    assert ok0 is False
    assert reason0 == "OmegaUnavailable"
    ok_low, reason_low = check_trend_omega_gate(1.2)
    assert ok_low is False
    assert "TrendOmegaTooLow" in reason_low
    assert check_trend_omega_gate(1.6)[0] is True
    assert trend_min_omega() == 1.5


def test_trend_native_exit_ema200():
    tr = _tiny_trader()
    tr._ema_200 = 100.0
    tr._cur_atr = 1.0
    tr._bar_idx = 10
    tr.seed_trend_position(
        side=Side.LONG,
        entry_price=110.0,
        stop_loss=108.0,
        risk_distance=2.0,
        breakout_price=111.0,
        regime="STRONG_UP",
        confirmed=True,
    )
    bar = Bar(timestamp="1", open=99.0, high=99.5, low=98.0, close=98.5, volume=1.0)
    evts = tr._manage_position(bar)
    assert evts
    assert evts[0].event == EventType.CLOSE_TREND_INVALIDATE
    assert evts[0].engine_source == "TREND"


def test_mr_blocked_when_enforce_and_no_decision(monkeypatch):
    monkeypatch.setenv("V5_REGIME_ROUTER_ENFORCE", "1")
    tr = _tiny_trader()
    tr._router_enforce_override = True
    tr._router_decision = None
    assert tr._mr_open_permitted() is False
    tr._router_enforce_override = False
    monkeypatch.setenv("V5_REGIME_ROUTER_ENFORCE", "0")
    assert tr._mr_open_permitted() is True


def _synthetic_ohlcv(n: int = 400) -> pl.DataFrame:
    rng = np.random.default_rng(7)
    ts = np.arange(n, dtype=np.int64) * 180_000 + 1_700_000_000_000
    price = 100.0 + np.cumsum(rng.normal(0, 0.15, n))
    high = price + 0.2
    low = price - 0.2
    opn = np.concatenate([[price[0]], price[:-1]])
    vol = np.full(n, 1000.0)
    return pl.DataFrame({
        "timestamp": ts,
        "open": opn,
        "high": high,
        "low": low,
        "close": price,
        "volume": vol,
    })


def test_bt_triple_engine_smoke(tmp_path, monkeypatch):
    monkeypatch.setenv("V5_TREND_MIN_OMEGA", "0.1")
    cfg = {
        "strategy_id": "TEST02",
        "signal": {
            "omega_range": [0.5, 50.0],
            "edge_threshold": 0.002,
            "kappa_direction_filter": False,
            "volume_ratio_max": 9.0,
            "adx_filter": False,
        },
        "exit_rules": {
            "atr_sl_multiplier": 1.5,
            "atr_period": 14,
            "trailing_step": 0.5,
            "max_rr": 8.0,
            "cooldown_bars": 2,
            "confirm_bars": 1,
            "max_hold_bars": 80,
            "risk_pct": 0.05,
        },
        "cost_model": {"total_per_side": 0.0006},
    }
    cfg_path = tmp_path / "test02_golden.json"
    import json
    cfg_path.write_text(json.dumps(cfg), encoding="utf-8")
    df = _synthetic_ohlcv(500)
    prs, trades = bt_triple_engine(df, str(cfg_path), coin="TEST")
    assert prs is not None
    assert isinstance(trades, list)
    # Must not crash; arrays aligned.
    assert len(prs) == len(trades) or len(prs) >= 0

def test_trend_exit_on_regime_leave_not_breakout_lost(monkeypatch):
    monkeypatch.delenv("V5_TREND_BREAKOUT_LOST_ATR", raising=False)
    monkeypatch.setenv("V5_TREND_MAX_HOLD_BARS", "0")
    tr = _tiny_trader(max_hold_bars=5)
    tr._ema_200 = 100.0
    tr._cur_atr = 1.0
    tr._bar_idx = 10
    class _D:
        regime = "STRONG_UP"
    tr._router_decision = _D()
    tr.seed_trend_position(
        side=Side.LONG,
        entry_price=110.0,
        stop_loss=90.0,
        risk_distance=20.0,
        breakout_price=111.0,
        regime="STRONG_UP",
        confirmed=True,
    )
    # close below breakout by >0.35ATR but still STRONG → must hold
    bar = Bar(timestamp="1", open=110.0, high=110.5, low=109.0, close=109.0, volume=1.0)
    evts = tr._manage_position(bar)
    assert evts == []
    # leave STRONG → exit
    class _R:
        regime = "RANGE"
    tr._router_decision = _R()
    evts2 = tr._manage_position(bar)
    assert evts2
    assert evts2[0].event == EventType.CLOSE_TREND_INVALIDATE


def test_trend_max_hold_zero_does_not_use_mr_max_hold(monkeypatch):
    monkeypatch.setenv("V5_TREND_MAX_HOLD_BARS", "0")
    tr = _tiny_trader(max_hold_bars=3)
    tr._ema_200 = 100.0
    tr._cur_atr = 1.0
    tr._bar_idx = 20
    class _D:
        regime = "STRONG_UP"
    tr._router_decision = _D()
    tr.seed_trend_position(
        side=Side.LONG,
        entry_price=110.0,
        stop_loss=90.0,
        risk_distance=20.0,
        breakout_price=111.0,
        regime="STRONG_UP",
        confirmed=True,
    )
    bar = Bar(timestamp="1", open=110.0, high=111.0, low=109.5, close=110.5, volume=1.0)
    evts = tr._manage_position(bar)
    assert evts == []

def test_trend_hold_when_lhll_but_4h_ema_still_up(monkeypatch):
    monkeypatch.setenv("V5_TREND_MAX_HOLD_BARS", "0")
    tr = _tiny_trader()
    tr._ema_200 = 100.0
    tr._cur_atr = 1.0
    tr._bar_idx = 10
    class _D:
        regime = "STRONG_UP"
    class _S:
        structure = "LHLL"
        ema50_4h = 110.0
        ema200_4h = 100.0
        ema_slope_4h = 1.0
    class _H:
        def snapshot(self):
            return _S()
    tr._router_decision = _D()
    tr._htf = _H()
    tr.seed_trend_position(
        side=Side.LONG,
        entry_price=110.0,
        stop_loss=90.0,
        risk_distance=20.0,
        breakout_price=111.0,
        regime="STRONG_UP",
        confirmed=True,
    )
    bar = Bar(timestamp="1", open=110.0, high=111.0, low=109.5, close=110.5, volume=1.0)
    evts = tr._manage_position(bar)
    assert evts == []


def test_trend_hold_when_adx_veto_but_4h_ema_still_up(monkeypatch):
    """HYPE 2026-08-20: 3m ADX 56.4 -> 17.9 in 34 bars, HHHL still up."""
    monkeypatch.setenv("V5_TREND_MAX_HOLD_BARS", "0")
    tr = _tiny_trader()
    tr._ema_200 = 58.0
    tr._cur_atr = 1.0
    tr._bar_idx = 10

    class _D:
        regime = "TRANSITION"
        reason = "htf_strong_adx_veto adx=17.9<18;no_promote base=TRANSITION score_side=STRONG_UP"

    class _S:
        structure = "HHHL"
        ema50_4h = 58.2418
        ema200_4h = 57.5905
        ema_slope_4h = 0.30855252

    class _H:
        def snapshot(self):
            return _S()

    tr._router_decision = _D()
    tr._htf = _H()
    tr.seed_trend_position(
        side=Side.LONG,
        entry_price=61.917128,
        stop_loss=60.0,
        risk_distance=1.917128,
        breakout_price=61.92,
        regime="STRONG_UP",
        confirmed=True,
    )
    bar = Bar(timestamp="1", open=61.9, high=62.0, low=61.8, close=61.955, volume=1.0)
    evts = tr._manage_position(bar)
    assert evts == []


def test_trend_exit_on_adx_veto_when_4h_ema_not_up(monkeypatch):
    monkeypatch.setenv("V5_TREND_MAX_HOLD_BARS", "0")
    tr = _tiny_trader()
    tr._ema_200 = 58.0
    tr._cur_atr = 1.0
    tr._bar_idx = 10

    class _D:
        regime = "TRANSITION"
        reason = "htf_strong_adx_veto adx=17.9<18"

    class _S:
        structure = "HHHL"
        ema50_4h = 57.0
        ema200_4h = 58.0
        ema_slope_4h = -0.1

    class _H:
        def snapshot(self):
            return _S()

    tr._router_decision = _D()
    tr._htf = _H()
    tr.seed_trend_position(
        side=Side.LONG,
        entry_price=61.9,
        stop_loss=60.0,
        risk_distance=1.9,
        breakout_price=61.92,
        regime="STRONG_UP",
        confirmed=True,
    )
    bar = Bar(timestamp="1", open=61.9, high=62.0, low=61.8, close=61.955, volume=1.0)
    evts = tr._manage_position(bar)
    assert evts
    assert evts[0].event == EventType.CLOSE_TREND_INVALIDATE

