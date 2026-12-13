"""R2 audit: warmup omega, pending-omega confirm, Stage3 ladder, Zero-Liq R sync."""

from __future__ import annotations

from engine.run_env_snapshot import dotenv_drift, history_klines_limit
from engine.trader import Bar, EventType, OpenPosition, Side, V4LiveTrader, kappa_mom5_blocks


def _trader(**kwargs) -> V4LiveTrader:
    kw = dict(
        coin="TEST",
        omega_low=0.7,
        omega_high=6.0,
        edge_thr=0.0,
        use_kappa_filter=False,
        vol_max=9999.0,
        atr_sl=2.0,
        atr_period=14,
        trail_step=0.2,
        max_rr=3.0,
        cooldown=0,
        confirm_bars=1,
        max_hold_bars=100,
        risk_pct=0.05,
        cost_per_side=0.0006,
        stage1_roi=0.5,
        stage2_roi=1.0,
        stage3_roi=2.0,
        kappa_window=480,
    )
    kw.update(kwargs)
    t = V4LiveTrader(**kw)
    t.live_leverage = 20
    t._bar_idx = 100
    t._cur_atr = 1.0
    t._last_flatten_ts = 0.0
    t._force_flatten_pending = False
    t._last_exit_bar = 0
    return t


def test_kappa_degrades_before_full_window(monkeypatch):
    monkeypatch.setenv("V5_KAPPA_MIN_PERIODS", "20")
    t = _trader(kappa_window=480)
    for i in range(25):
        bar = Bar(
            timestamp=str(i),
            open=100.0,
            high=101.0,
            low=99.0,
            close=100.5,
            volume=10.0,
        )
        t._update_indicators(bar)
    assert t._amp_buf.count == 25
    assert t._amp_buf.ready is False
    assert t._amp_buf.ready_for(20) is True
    assert not __import__("math").isnan(t._cur_omega)
    assert t._cur_omega > 0.0


def test_entry_uses_pending_omega_when_current_dead():
    t = _trader()
    t._pending_omega = 3.2
    t._cur_omega = 0.0
    t._pending_signal_side = Side.LONG
    bar = Bar(timestamp="1", open=100.0, high=101.0, low=99.0, close=100.2, volume=10.0)
    evt = t._try_open(bar, Side.LONG)
    assert evt is not None
    assert evt.event == EventType.OPEN_LONG
    assert abs(float(evt.omega) - 3.2) < 1e-9


def test_entry_rejects_omega_spike_vs_pending(monkeypatch):
    monkeypatch.setenv("V5_OPEN_MAX_OMEGA", "8")
    monkeypatch.setenv("V5_OMEGA_UNSTABLE_MULT", "2.5")
    t = _trader(omega_high=12.0)
    t._pending_omega = 3.2
    t._cur_omega = 22.0
    t._pending_signal_side = Side.LONG
    bar = Bar(timestamp="1", open=100.0, high=101.0, low=99.0, close=100.2, volume=10.0)
    assert t._try_open(bar, Side.LONG) is None
    assert "Omega" in str(t._last_open_block_reason)


def test_stage3_uses_ladder_dd_not_trail_step():
    t = _trader()
    ep, sd = 100.0, 1.0
    t._position = OpenPosition(
        side=Side.LONG,
        entry_bar=1,
        entry_price=ep,
        entry_price_raw=ep,
        stop_loss=ep - sd,
        risk_distance=sd,
        best_r=2.0,
        confirmed=True,
    )
    # high makes best_r=2.4; ladder lock = 2.4 * 0.70 = 1.68 (dd=30% default)
    bar = Bar(timestamp="1", open=102.0, high=102.4, low=101.8, close=102.1, volume=1.0)
    evts = t._manage_position(bar)
    trail = [e for e in evts if e.event == EventType.TRAIL_UPDATE]
    assert trail, f"expected TRAIL_UPDATE, got {[e.event for e in evts]}"
    assert not any(e.event == EventType.CLOSE_TRAIL for e in evts)
    expected = ep + 2.4 * (1.0 - 0.30) * sd
    assert abs(float(trail[0].new_trail_stop) - expected) < 1e-6
    # old bug: trail_step lock would be ep + (2.4-0.2)*sd = 102.2, tighter than ladder
    assert float(trail[0].new_trail_stop) < ep + (2.4 - 0.2) * sd


def test_live_does_not_manage_unconfirmed_open():
    t = _trader()
    t.audit_source = "live"
    t._position = OpenPosition(
        side=Side.LONG,
        entry_bar=1,
        entry_price=100.0,
        entry_price_raw=100.0,
        stop_loss=99.0,
        risk_distance=1.0,
        confirmed=False,
    )
    stop_bar = Bar(timestamp="1", open=100.0, high=100.2, low=98.0, close=98.5, volume=1.0)
    assert t._manage_position(stop_bar) == []
    t.confirm_open_filled(entry_time=1.0, quantity=1.0)
    assert any(e.event == EventType.CLOSE_STOP for e in t._manage_position(stop_bar))


def test_zero_liq_syncs_risk_distance():
    t = _trader(atr_sl=50.0)  # ATR stop far beyond 60% margin at 20x
    t.live_leverage = 20
    t.max_margin_loss_ratio = 0.6
    t._cur_omega = 3.0
    t._cur_atr = 1.0  # sd = 50, ep=100 → sl would be 50, zero-liq = 100*(1-0.6/20)=97
    t._pending_signal_side = Side.LONG
    bar = Bar(timestamp="1", open=100.0, high=101.0, low=99.0, close=100.2, volume=10.0)
    evt = t._try_open(bar, Side.LONG)
    assert evt is not None
    pos = t._position
    assert pos is not None
    assert abs(pos.risk_distance - abs(pos.entry_price - pos.stop_loss)) < 1e-8
    assert pos.risk_distance < 10.0  # clamped, not ATR*50


def test_gear_lock_env_floor_blocks_early_lock(monkeypatch):
    monkeypatch.setenv("V5_GEAR_LOCK_MIN_START_PCT", "70")
    t = _trader()
    t.profit_protect = {
        "mode": "gear_lock_profit",
        "iso_gain_pct": 18.0,
        "start_lock_gain_pct": 30.0,
        "step_gain_pct": 7.0,
        "step_lock_pct": 20.0,
    }
    t._position = OpenPosition(
        side=Side.LONG,
        entry_bar=1,
        entry_price=100.0,
        entry_price_raw=100.0,
        stop_loss=95.0,
        risk_distance=2.0,
        best_r=0.0,
        best_gain_pct=0.0,
        confirmed=True,
    )
    # 40% margin ROI at 20x — above JSON 30, below env 70
    evts = t.maybe_profit_protect_by_mark(mark_price=102.0, now_ts=1_000_000.0)
    assert evts == []


def test_dotenv_drift_detects_stale_run_env():
    drift = dotenv_drift(
        {"V5_LIVE_RISK_PCT": "0.05", "V5_FLAT_BLOCK_ALL": "1"},
        {"V5_LIVE_RISK_PCT": "0.03", "V5_FLAT_BLOCK_ALL": "0"},
        respect_config_pin=False,
    )
    keys = {d["key"] for d in drift}
    assert "V5_LIVE_RISK_PCT" in keys
    assert "V5_FLAT_BLOCK_ALL" in keys


def test_dotenv_drift_skips_pinned_when_config_pin_on():
    drift = dotenv_drift(
        {
            "V5_LIVE_CONFIG_PIN": "1",
            "OPEN_ALLOW_TIERS": "SAB",
            "HISTORY_KLINES_LIMIT": "1500",
            "V5_LIVE_RISK_PCT": "0.05",
        },
        {
            "OPEN_ALLOW_TIERS": "SA",
            "HISTORY_KLINES_LIMIT": "800",
            "V5_LIVE_RISK_PCT": "0.03",
        },
    )
    keys = {d["key"] for d in drift}
    assert "OPEN_ALLOW_TIERS" not in keys
    assert "HISTORY_KLINES_LIMIT" not in keys
    assert "V5_LIVE_RISK_PCT" not in keys


def test_dotenv_drift_allows_pinned_only_mismatch_without_flag():
    drift = dotenv_drift(
        {
            "OPEN_ALLOW_TIERS": "SAB",
            "HISTORY_KLINES_LIMIT": "1500",
        },
        {
            "OPEN_ALLOW_TIERS": "SA",
            "HISTORY_KLINES_LIMIT": "800",
        },
    )
    assert drift == []


def test_history_klines_limit_floor(monkeypatch):
    monkeypatch.setenv("HISTORY_KLINES_LIMIT", "200")
    assert history_klines_limit() == 480
    monkeypatch.setenv("HISTORY_KLINES_LIMIT", "800")
    assert history_klines_limit() == 800


def test_rvr_uses_4x_not_3x(monkeypatch):
    monkeypatch.setenv("V5_RVR_ENTITY_MULT", "4")
    t = _trader(kappa_window=20)
    # Fill entity mean ≈ 1.0 over 20 bars, then a 3.5x bar must NOT be event,
    # a 4.2x bar must be event.
    for i in range(20):
        t._update_indicators(Bar(str(i), 100.0, 101.0, 99.0, 101.0, 10.0))  # amp=1
    t._update_indicators(Bar("spike3", 100.0, 104.0, 99.0, 103.2, 10.0))  # amp=3.2 < 4x
    assert t._cur_is_event is False
    t._update_indicators(Bar("spike4", 100.0, 111.0, 99.0, 110.0, 10.0))  # amp=10 > 4x
    assert t._cur_is_event is True


def test_effective_omega_high_caps_uncapped_900(monkeypatch):
    monkeypatch.setenv("V5_OPEN_MAX_OMEGA", "12")
    t = _trader(omega_high=900.0)
    assert t._effective_omega_high() == 12.0
    t.omega_high = 7.0
    assert t._effective_omega_high() == 7.0
    t.omega_high = 25.0
    assert t._effective_omega_high() == 12.0


def test_check_signal_rejects_spike_when_coin_uncapped_900(monkeypatch):
    monkeypatch.setenv("V5_OPEN_MAX_OMEGA", "12")
    t = _trader(omega_high=900.0, omega_low=1.1)
    t._cur_omega = 14.25
    t._cur_is_event = False
    t._last_exit_bar = -999
    t._bar_idx = 100
    assert t._check_signal(Bar("1", 100.0, 101.0, 99.0, 100.0, 10.0)) is None


def test_dual_edge_overlap_is_ambiguous_not_short():
    t = _trader(edge_thr=0.002)
    t._cur_omega = 2.0
    t._cur_vol_ratio = 0.5
    t._cur_is_event = False
    t._cur_h_max_4h = 100.1
    t._cur_l_min_4h = 99.9
    bar = Bar("1", 100.0, 100.2, 99.8, 100.0, 10.0)
    assert t._check_signal(bar) is None


def test_resume_burst_has_distinct_signal_and_entry_labels(monkeypatch):
    monkeypatch.setattr(
        "engine.orthogonal.resume_burst.resume_side",
        lambda *_args, **_kwargs: "LONG",
    )
    monkeypatch.setattr(
        "engine.trader.check_alpha_override",
        lambda *_args, **_kwargs: {"allowed": True, "triggered": False},
    )
    t = _trader(edge_thr=0.002)
    t._cur_omega = 2.0
    t._cur_vol_ratio = 2.0
    t._cur_is_event = False
    t._cur_h_max_4h = 110.0
    t._cur_l_min_4h = 100.0
    bar = Bar("1713600000000", 100.2, 100.3, 99.8, 100.1, 10.0)
    assert t._check_signal(bar) == Side.LONG
    assert t._signal_entry_mode == "MR_RESUME_BURST"
    assert t._make_pending_signal_id(Side.LONG).endswith("mr-resume-burst-v1")
    t._pending_entry_mode = t._signal_entry_mode
    t._pending_omega = 2.0
    evt = t._try_open(bar, Side.LONG)
    assert evt is not None
    assert evt.entry_mode == "MR_RESUME_BURST"


def test_effective_confirm_bars_caps_golden_eight(monkeypatch):
    monkeypatch.setenv("V5_LIVE_CONFIRM_BARS_MAX", "3")
    monkeypatch.setenv("V5_LIVE_CONFIRM_BARS_S", "1")
    t = _trader()
    t.confirm_bars = 8
    t._pending_tier = "A"
    t._pending_omega = 2.4
    assert t.effective_confirm_bars() == 3
    t._pending_tier = "S"
    t._pending_omega = 4.0
    assert t.effective_confirm_bars() == 1


def test_kappa_near_zero_is_not_a_veto(monkeypatch):
    monkeypatch.setenv("V5_KAPPA_MOM5_EPS", "1e-6")
    assert kappa_mom5_blocks(0.0, side="SHORT") is False
    assert kappa_mom5_blocks(-0.0, side="LONG") is False
    assert kappa_mom5_blocks(1e-9, side="SHORT") is False
    assert kappa_mom5_blocks(-1e-9, side="LONG") is False
    assert kappa_mom5_blocks(0.0002, side="SHORT") is True
    assert kappa_mom5_blocks(-0.0002, side="LONG") is True
    assert kappa_mom5_blocks(-0.0002, side="SHORT") is False
    assert kappa_mom5_blocks(0.0002, side="LONG") is False
