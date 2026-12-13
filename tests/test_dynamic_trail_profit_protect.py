"""Regression: dynamic trailing + mark profit-protect must actually fire."""

from __future__ import annotations

import json

import pytest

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


def test_cross_rung_first_print_protects_less_than_the_prior_rung():
    """Larger first favorable print can lock a weaker stop. Step is unchanged.

    Entry 100, 1R = 1, initial stop 99, step 0.2R, first rung 0.5R.
    The principle that a larger favorable move must not weaken the floor
    is recorded here and is not applied in this commit.
    """
    def _long(best: float):
        t = _trader()
        t._position = OpenPosition(
            side=Side.LONG,
            entry_bar=1,
            entry_price=100.0,
            entry_price_raw=100.0,
            stop_loss=99.0,
            risk_distance=1.0,
            best_r=best,
            confirmed=True,
        )
        t._last_mark_trail_ts = 0.0
        return t

    just_under = _long(0.49)
    ev_under = just_under.maybe_dynamic_trail_by_mark(mark_price=100.49, now_ts=1_000_000.0)
    assert ev_under and just_under._position.stop_loss == pytest.approx(100.29)

    jumped = _long(0.50)
    ev_jump = jumped.maybe_dynamic_trail_by_mark(mark_price=100.50, now_ts=1_000_000.0)
    assert ev_jump and jumped._position.stop_loss == pytest.approx(100.0)
    assert jumped._position.stop_loss < just_under._position.stop_loss

    walked = _long(0.49)
    walked.maybe_dynamic_trail_by_mark(mark_price=100.49, now_ts=1_000_000.0)
    walked._last_mark_trail_ts = 0.0
    walked.maybe_dynamic_trail_by_mark(mark_price=100.50, now_ts=1_000_060.0)
    assert walked._position.stop_loss == pytest.approx(100.29)


def test_aligned_hold_skip_records_stop_and_joins_the_exit(monkeypatch, tmp_path):
    monkeypatch.setattr("engine.trader.hold_with_trend", lambda side, lean="": True)
    t = _trader()
    t._state_dir = tmp_path
    t._position = OpenPosition(
        side=Side.LONG,
        entry_bar=1,
        entry_price=100.0,
        entry_price_raw=100.0,
        stop_loss=99.0,
        risk_distance=1.0,
        best_r=1.2,
        confirmed=True,
    )
    t._last_mark_trail_ts = 0.0
    assert t.maybe_dynamic_trail_by_mark(mark_price=101.2, now_ts=1_000_000.0) == []
    assert t._position.stop_loss == 99.0
    from engine.live.hold_trail_skip import note_hold_trail_exit

    life = t._position.position_lifecycle_id
    note_hold_trail_exit(t, exit_reason="CLOSE_STOP", pnl_r=-0.2, lifecycle_id=life)
    lines = (tmp_path / "aligned_hold_trail_skip.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    skip = json.loads(lines[0])
    done = json.loads(lines[1])
    assert skip["kind"] == "skip" and skip["reason"] == "mark_dynamic_trail"
    assert skip["position_lifecycle_id"] == life
    assert skip["best_r"] == pytest.approx(1.2)
    assert skip["local_stop"] == pytest.approx(99.0)
    assert skip["mark_r"] == pytest.approx(1.2)
    assert skip["guard_program_version"]
    assert skip["guard_decision_version"] != skip["guard_program_version"]
    assert done["kind"] == "exit_intent" and done["position_lifecycle_id"] == life
    assert done["verified"] is False

    short = OpenPosition(
        side=Side.SHORT,
        entry_bar=20,
        entry_price=100.0,
        entry_price_raw=100.0,
        stop_loss=101.0,
        risk_distance=1.0,
        confirmed=True,
    )
    short.position_lifecycle_id = "life-short"
    t._position = short
    note_hold_trail_exit(t, exit_reason="CLOSE_STOP", pnl_r=0.1, lifecycle_id="life-short")
    again = (tmp_path / "aligned_hold_trail_skip.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(again) == 2
    assert json.loads(again[1])["side"] == "LONG"


def test_skip_throttle_uses_the_last_successful_write(monkeypatch, tmp_path):
    monkeypatch.setattr("engine.trader.hold_with_trend", lambda side, lean="": True)
    t = _trader()
    t._state_dir = tmp_path
    t._position = OpenPosition(
        side=Side.LONG,
        entry_bar=1,
        entry_price=100.0,
        entry_price_raw=100.0,
        stop_loss=99.0,
        risk_distance=1.0,
        best_r=1.2,
        confirmed=True,
    )
    t._position.position_lifecycle_id = "life-1"
    for step in range(0, 91, 10):
        t.maybe_dynamic_trail_by_mark(mark_price=101.2 + step * 0.0001, now_ts=1_000_000.0 + step)
    lines = (tmp_path / "aligned_hold_trail_skip.jsonl").read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2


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
