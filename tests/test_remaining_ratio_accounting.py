"""Partial-close R must use remaining_ratio. Do not double-count harvest."""

from __future__ import annotations

import numpy as np

from engine.backtest import calc_metrics
from engine.trader import (
    Bar,
    EventType,
    OpenPosition,
    Side,
    V4LiveTrader,
    apply_remaining_close,
)


def test_apply_remaining_close_math():
    slice_r, rem = apply_remaining_close(1.0, 3.0, 0.8)
    assert abs(slice_r - 2.4) < 1e-12
    assert abs(rem - 0.2) < 1e-12
    slice2, rem2 = apply_remaining_close(rem, 2.5, 1.0)
    assert abs(slice2 - 0.5) < 1e-12
    assert abs(rem2) < 1e-12
    assert abs(slice_r + slice2 - (0.8 * 3.0 + 0.2 * 2.5)) < 1e-12


def _trader(*, max_rr: float = 1.5) -> V4LiveTrader:
    t = V4LiveTrader(
        coin="TEST",
        omega_low=0.7,
        omega_high=6.0,
        edge_thr=0.0,
        use_kappa_filter=False,
        vol_max=9999.0,
        atr_sl=2.0,
        atr_period=14,
        trail_step=0.2,
        max_rr=max_rr,
        cooldown=0,
        confirm_bars=1,
        max_hold_bars=200,
        risk_pct=0.05,
        cost_per_side=0.0,
        stage1_roi=0.5,
        stage2_roi=1.0,
        stage3_roi=99.0,
        kappa_window=480,
    )
    t.live_leverage = 12
    t._cur_atr = 1.0
    t._cur_omega = 9.0
    t._last_flatten_ts = 0.0
    t._force_flatten_pending = False
    t._last_exit_bar = 0
    t._last_liquidation_check_ts = 10**12
    return t


def test_max_rr_harvest_then_trail_does_not_double_count():
    t = _trader(max_rr=1.5)
    t._bar_idx = 10
    t._position = OpenPosition(
        side=Side.LONG,
        entry_bar=8,
        entry_price=100.0,
        entry_price_raw=100.0,
        stop_loss=98.0,
        risk_distance=2.0,
        best_r=0.0,
        confirmed=True,
        cost_per_side=0.0,
        engine_source="MR",
        remaining_ratio=1.0,
        position_qty=10.0,
    )
    bar1 = Bar(timestamp="1", open=100.0, high=104.0, low=100.0, close=103.0, volume=1.0)
    ev1 = t._manage_position(bar1)
    harvest = [e for e in ev1 if e.event == EventType.CLOSE_MAX_RR]
    assert harvest, [e.event for e in ev1]
    assert abs(harvest[0].close_ratio - 0.80) < 1e-9
    assert t._position is not None
    assert abs(t._position.remaining_ratio - 0.20) < 1e-9
    assert abs(t._position.position_qty - 2.0) < 1e-9
    full_h = (103.0 - 100.0) / 2.0
    assert abs(harvest[0].pnl_r - 0.80 * full_h) < 1e-6

    t._bar_idx = 11
    bar2 = Bar(timestamp="2", open=103.0, high=103.0, low=100.9, close=101.2, volume=1.0)
    ev2 = t._manage_position(bar2)
    finals = [e for e in ev2 if e.event.value.startswith("CLOSE_") and e.event != EventType.CLOSE_MAX_RR]
    assert finals, [e.event for e in ev2]
    # HISTORICAL_R_MARK=SL_R_USED_MFE_UNTIL_20260917: previously 1.8 from best_r-trail.
    # Stop is 101 after trail; R must be (101-100)/2 = 0.5, scaled by remaining 0.2.
    expected_unscaled = 0.5
    assert abs(finals[0].pnl_r - 0.20 * expected_unscaled) < 1e-6
    total = harvest[0].pnl_r + finals[0].pnl_r
    assert abs(total - (0.80 * full_h + 0.20 * expected_unscaled)) < 1e-6
    assert total < harvest[0].pnl_r + expected_unscaled


def test_full_close_without_harvest_unchanged():
    t = _trader(max_rr=99.0)
    t._bar_idx = 10
    t._position = OpenPosition(
        side=Side.LONG,
        entry_bar=8,
        entry_price=100.0,
        entry_price_raw=100.0,
        stop_loss=98.0,
        risk_distance=2.0,
        best_r=0.0,
        confirmed=True,
        cost_per_side=0.0,
        engine_source="MR",
    )
    bar = Bar(timestamp="1", open=100.0, high=100.1, low=97.5, close=99.0, volume=1.0)
    evts = t._manage_position(bar)
    closes = [e for e in evts if e.event in {EventType.CLOSE_STOP, EventType.CLOSE_TRAIL}]
    assert closes
    assert abs(closes[0].pnl_r + 1.0) < 1e-6


def test_calc_metrics_drawdown_starts_at_zero():
    m = calc_metrics(np.asarray([-1.0, -1.0, -1.0]), years=1.0, risk_pct=0.05)
    assert m is not None
    assert abs(m["max_dd_R"] - 3.0) < 1e-9
    assert abs(m["dd_pct"] - 15.0) < 1e-9
