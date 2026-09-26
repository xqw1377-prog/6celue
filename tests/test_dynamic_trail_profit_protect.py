"""Regression: dynamic trailing + mark profit-protect must actually fire."""

from __future__ import annotations

from engine.trader import Bar, EventType, OpenPosition, Side, TradeEvent, V4LiveTrader


def _trader() -> V4LiveTrader:
    t = V4LiveTrader(
        coin="TEST",
        omega_low=0.0,
        omega_high=9999.0,
        edge_thr=0.0,
        use_kappa_filter=False,
        vol_max=9999.0,
        atr_sl=2.0,
        atr_period=14,
        trail_step=0.2,
        max_rr=3.0,
        cooldown=1,
        confirm_bars=1,
        max_hold_bars=100,
        risk_pct=0.05,
        cost_per_side=0.0006,
        stage1_roi=0.5,
        stage2_roi=1.0,
        stage3_roi=2.0,
    )
    t.live_leverage = 20
    t._bar_idx = 10
    t._cur_atr = 1.0
    return t


def test_stage0_bar_trail_emits_without_nameerror():
    t = _trader()
    ep = 100.0
    sd = 1.0
    t._position = OpenPosition(
        side=Side.LONG,
        entry_bar=1,
        entry_price=ep,
        entry_price_raw=ep,
        stop_loss=ep - sd,
        risk_distance=sd,
        best_r=0.25,
        confirmed=True,
    )
    # cr from high = 0.30 → Stage0 band (trail_step 0.2 .. stage1 0.5)
    bar = Bar(timestamp="1", open=100.0, high=100.30, low=99.9, close=100.25, volume=1.0)
    evts = t._manage_position(bar)
    trail = [e for e in evts if e.event == EventType.TRAIL_UPDATE]
    assert trail, f"expected Stage0 TRAIL_UPDATE, got {[e.event for e in evts]}"
    assert trail[0].new_trail_stop > (ep - sd)


def test_stage0_mark_trail_emits():
    t = _trader()
    ep = 100.0
    sd = 1.0
    t._position = OpenPosition(
        side=Side.LONG,
        entry_bar=1,
        entry_price=ep,
        entry_price_raw=ep,
        stop_loss=ep - sd,
        risk_distance=sd,
        best_r=0.25,
        confirmed=True,
    )
    t._last_mark_trail_ts = 0.0
    evts = t.maybe_dynamic_trail_by_mark(mark_price=100.30, now_ts=1_000_000.0)
    assert evts and evts[0].event == EventType.TRAIL_UPDATE
    assert evts[0].new_trail_stop > (ep - sd)


def test_trend_probe_does_not_mark_trail():
    t = _trader()
    ep = 0.406
    sd = 0.0017375
    t._position = OpenPosition(
        side=Side.LONG,
        entry_bar=1,
        entry_price=ep,
        entry_price_raw=ep,
        stop_loss=ep - sd,
        risk_distance=sd,
        best_r=0.46,
        confirmed=True,
        engine_source="TREND",
        entry_mode="FAST_PROBE",
    )
    t._last_mark_trail_ts = 0.0
    evts = t.maybe_dynamic_trail_by_mark(mark_price=0.4068, now_ts=1_000_000.0)
    assert evts == []
    assert t._position.stop_loss == ep - sd


def test_harvest_event_sets_close_ratio_80():
    evt = TradeEvent(
        event=EventType.CLOSE_MAX_RR,
        coin="TEST",
        timestamp="1",
        bar_index=1,
        side=Side.LONG,
        close_ratio=0.80,
    )
    assert float(evt.close_ratio) == 0.80


def test_profit_protect_gear_lock_tightens_stop(monkeypatch):
    monkeypatch.setenv("V5_GEAR_LOCK_MIN_START_PCT", "0")
    t = _trader()
    t.profit_protect = {
        "mode": "gear_lock_profit",
        "iso_gain_pct": 18.0,
        "start_lock_gain_pct": 30.0,
        "step_gain_pct": 7.0,
        "step_lock_pct": 20.0,
    }
    ep = 100.0
    mp = 102.0  # 40% margin ROI at 20x
    t._position = OpenPosition(
        side=Side.LONG,
        entry_bar=1,
        entry_price=ep,
        entry_price_raw=ep,
        stop_loss=95.0,
        risk_distance=2.0,
        best_r=0.0,
        best_gain_pct=0.0,
        confirmed=True,
    )
    evts = t.maybe_profit_protect_by_mark(mark_price=mp, now_ts=1_000_000.0)
    assert evts and evts[0].event == EventType.TRAIL_UPDATE
    assert evts[0].new_trail_stop >= ep * (1.0 + 0.18 / 20.0) - 1e-9


def test_hermes_mark_hooks_exist_and_are_safe():
    t = _trader()
    assert t.maybe_hermes_takeprofit_audit_by_mark(mark_price=1.0) == []
    assert t.maybe_hermes_stoploss_audit_by_mark(mark_price=1.0) == []
