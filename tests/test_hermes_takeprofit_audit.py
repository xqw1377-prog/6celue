"""Hermes TP must audit peak-ROI pullbacks and keep adopt peaks in margin-ROI %."""

from __future__ import annotations

from engine.hermes_takeprofit_audit import maybe_takeprofit_audit
from engine.trader import OpenPosition, Side, V4LiveTrader


def _trader() -> V4LiveTrader:
    t = V4LiveTrader(
        coin="TAO",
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
    t.live_leverage = 12
    t._bar_idx = 20
    t._cur_atr = 1.0
    return t


def test_takeprofit_audits_ten_pt_pullback_not_five(monkeypatch, tmp_path):
    monkeypatch.setenv("V5_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("V5_HERMES_TAKEPROFIT_ENABLE", "1")
    monkeypatch.setenv("V5_HERMES_TP_AUDIT_DD_PCT", "10")
    monkeypatch.setenv("V5_HERMES_TP_MIN_BEST_ROI_PCT", "20")
    monkeypatch.setenv("V5_HERMES_TAKEPROFIT_USE_LLM", "0")
    five = maybe_takeprofit_audit(
        coin="TAO",
        side="LONG",
        pos_id="pos1",
        entry_price=236.04,
        mark_price=244.05,
        stop_loss=229.29,
        best_roi_pct=46.0,
        current_roi_pct=40.7,
        hold_bars=10,
        bar_ts_ms=1_700_000_000_000,
        now_ts=1_700_000_000.0,
        leverage=12.0,
        last_dd_step=0.0,
        last_audit_ts=0.0,
        policy_llm_enabled=False,
    )
    assert five is None
    fourteen = maybe_takeprofit_audit(
        coin="TAO",
        side="LONG",
        pos_id="pos1",
        entry_price=236.04,
        mark_price=243.71,
        stop_loss=229.29,
        best_roi_pct=53.0,
        current_roi_pct=39.0,
        hold_bars=10,
        bar_ts_ms=1_700_000_001_000,
        now_ts=1_700_000_001.0,
        leverage=12.0,
        last_dd_step=0.0,
        last_audit_ts=0.0,
        policy_llm_enabled=False,
    )
    assert fourteen is not None
    assert fourteen.drawdown_pct >= 13.0
    assert fourteen.decision in {"KEEP", "TIGHTEN", "EXIT"}


def test_small_winner_pullback_tightens_instead_of_exit(monkeypatch, tmp_path):
    """A 20% margin-ROI peak given back to 10% must not be flattened.

    That bank is smaller than the 50% margin stop, which is the October
    payoff inversion: average win +1.25 USDT versus average loss -2.74.
    """
    monkeypatch.setenv("V5_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("V5_HERMES_TAKEPROFIT_ENABLE", "1")
    monkeypatch.setenv("V5_HERMES_TP_AUDIT_DD_PCT", "10")
    monkeypatch.setenv("V5_HERMES_TP_FORCE_EXIT_DD_PCT", "20")
    monkeypatch.setenv("V5_HERMES_TP_MIN_BEST_ROI_PCT", "20")
    monkeypatch.setenv("V5_HERMES_TP_MIN_BANK_ROI_PCT", "50")
    monkeypatch.setenv("V5_HERMES_TAKEPROFIT_USE_LLM", "0")
    decision = maybe_takeprofit_audit(
        coin="TAO",
        side="SHORT",
        pos_id="pos-small",
        entry_price=100.0,
        mark_price=99.2,
        stop_loss=101.5,
        best_roi_pct=28.0,
        current_roi_pct=12.0,
        hold_bars=6,
        bar_ts_ms=1_700_000_200_000,
        now_ts=1_700_000_200.0,
        leverage=16.0,
        last_dd_step=0.0,
        last_audit_ts=0.0,
        policy_llm_enabled=False,
        snapshot_extra={"btc_trend_bias": "BULLISH", "symbol_bias": "BULLISH", "omega": 0.9},
    )
    assert decision is not None
    assert decision.decision == "TIGHTEN"
    assert "PROFIT_BELOW_STOP_SIZE" in str(decision.reason)


def test_winner_larger_than_stop_can_still_exit(monkeypatch, tmp_path):
    monkeypatch.setenv("V5_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("V5_HERMES_TAKEPROFIT_ENABLE", "1")
    monkeypatch.setenv("V5_HERMES_TP_FORCE_EXIT_DD_PCT", "20")
    monkeypatch.setenv("V5_HERMES_TP_MIN_BEST_ROI_PCT", "20")
    monkeypatch.setenv("V5_HERMES_TP_MIN_BANK_ROI_PCT", "50")
    monkeypatch.setenv("V5_HERMES_TAKEPROFIT_USE_LLM", "0")
    decision = maybe_takeprofit_audit(
        coin="TAO",
        side="LONG",
        pos_id="pos-large",
        entry_price=100.0,
        mark_price=104.0,
        stop_loss=98.0,
        best_roi_pct=90.0,
        current_roi_pct=64.0,
        hold_bars=20,
        bar_ts_ms=1_700_000_300_000,
        now_ts=1_700_000_300.0,
        leverage=16.0,
        last_dd_step=0.0,
        last_audit_ts=0.0,
        policy_llm_enabled=False,
    )
    assert decision is not None
    assert decision.decision == "EXIT"
    assert "PROFIT_BELOW_STOP_SIZE" not in str(decision.reason)


def test_takeprofit_off_writes_nothing(monkeypatch, tmp_path):
    monkeypatch.setenv("V5_STATE_DIR", str(tmp_path))
    monkeypatch.setenv("V5_HERMES_TAKEPROFIT_ENABLE", "0")
    decision = maybe_takeprofit_audit(
        coin="TAO",
        side="LONG",
        pos_id="pos1",
        entry_price=236.04,
        mark_price=243.71,
        stop_loss=229.29,
        best_roi_pct=53.0,
        current_roi_pct=39.0,
        hold_bars=10,
        bar_ts_ms=1_700_000_000_000,
        now_ts=1_700_000_000.0,
        leverage=12.0,
        last_dd_step=0.0,
        last_audit_ts=0.0,
        policy_llm_enabled=False,
    )
    assert decision is None
    assert not (tmp_path / "hermes_audit" / "takeprofit_audit.jsonl").exists()


def test_adopt_keeps_margin_roi_peak_not_price_fraction():
    t = _trader()
    t._position = OpenPosition(
        side=Side.LONG,
        entry_bar=1,
        entry_price=236.04,
        entry_price_raw=236.04,
        stop_loss=229.29,
        risk_distance=6.74,
        best_r=0.0,
        best_gain_pct=0.0,
        confirmed=True,
    )
    # 53% peak persisted; current mark ~39%; kline high is 4.42% price move.
    peak = t.apply_adopted_best_gain(
        kline_price_frac=0.044167,
        persisted_best_gain_pct=0.0,
        mark_price=243.71,
    )
    assert peak >= 50.0
    assert t._position.best_gain_pct >= 50.0


def test_adopt_does_not_divide_persisted_percent_by_100():
    t = _trader()
    t._position = OpenPosition(
        side=Side.LONG,
        entry_bar=1,
        entry_price=236.04,
        entry_price_raw=236.04,
        stop_loss=229.29,
        risk_distance=6.74,
        confirmed=True,
    )
    peak = t.apply_adopted_best_gain(
        kline_price_frac=0.0,
        persisted_best_gain_pct=53.2,
        mark_price=243.71,
    )
    assert peak >= 53.0


def test_runtime_pin_includes_hermes_tp_keys():
    from engine.live.runtime_pin import LIVE_PINNED_KEYS

    assert "V5_HERMES_TAKEPROFIT_ENABLE" in LIVE_PINNED_KEYS
    assert "V5_HERMES_ENTRY_AUDIT_ENABLE" in LIVE_PINNED_KEYS
    assert "V5_HERMES_TP_DD_STEP_PCT" in LIVE_PINNED_KEYS
