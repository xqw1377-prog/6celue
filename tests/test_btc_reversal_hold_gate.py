"""BTC-reversal hold gate + COUNTER_TREND BE lock must not smoke new lots."""

from __future__ import annotations

import pytest

from engine.alpha_override import BTCDirectionManager
from engine.btc_shock_reversal import BtcShockReversalManager
from engine.trader import Bar, EventType, OpenPosition, Side, V4LiveTrader


@pytest.fixture(autouse=True)
def _reset_shock():
    BtcShockReversalManager.reset()
    yield
    BtcShockReversalManager.reset()


def _trader() -> V4LiveTrader:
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
        max_rr=8.0,
        cooldown=0,
        confirm_bars=1,
        max_hold_bars=200,
        risk_pct=0.05,
        cost_per_side=0.0006,
        stage1_roi=0.5,
        stage2_roi=1.0,
        stage3_roi=2.0,
        kappa_window=480,
    )
    t.live_leverage = 12
    t._cur_atr = 1.0
    t._cur_omega = 9.0  # ghost-guard exempt so BTC-reversal is the path under test
    t._last_flatten_ts = 0.0
    t._force_flatten_pending = False
    t._last_exit_bar = 0
    t._last_liquidation_check_ts = 10**12  # skip margin-cap first-tick
    return t


def _long_pos(*, entry_bar: int, sl: float = 99.0) -> OpenPosition:
    return OpenPosition(
        side=Side.LONG,
        entry_bar=entry_bar,
        entry_price=100.0,
        entry_price_raw=100.0,
        stop_loss=sl,
        risk_distance=1.0,
        best_r=0.0,
        confirmed=True,
        cost_per_side=0.0006,
        engine_source="MR",
    )


def _set_btc(monkeypatch, *, position: str, direction: str, bias: str) -> None:
    monkeypatch.setattr(BTCDirectionManager, "get_position", classmethod(lambda cls: position))
    monkeypatch.setattr(BTCDirectionManager, "get_direction", classmethod(lambda cls: direction))
    monkeypatch.setattr(BTCDirectionManager, "get_trend_bias", classmethod(lambda cls: bias))


def test_new_long_does_not_snap_sl_to_entry_in_bearish(monkeypatch):
    monkeypatch.setenv("V5_COUNTER_TREND_BE_MIN_R", "0.3")
    _set_btc(monkeypatch, position="NONE", direction="FLAT", bias="BEARISH")
    t = _trader()
    t._bar_idx = 101
    t._position = _long_pos(entry_bar=100, sl=99.0)
    bar = Bar(timestamp="1", open=100.0, high=100.1, low=99.6, close=99.9, volume=1.0)
    evts = t._manage_position(bar)
    assert not any(e.event in {EventType.CLOSE_STOP, EventType.CLOSE_BTC_REVERSAL} for e in evts)
    assert t._position is not None
    assert abs(t._position.stop_loss - 99.0) < 1e-9


def test_profitable_counter_trend_still_locks_be(monkeypatch):
    monkeypatch.setenv("V5_COUNTER_TREND_BE_MIN_R", "0.3")
    _set_btc(monkeypatch, position="NONE", direction="FLAT", bias="BEARISH")
    t = _trader()
    t._bar_idx = 101
    t._position = _long_pos(entry_bar=100, sl=99.0)
    bar = Bar(timestamp="1", open=100.3, high=100.5, low=100.2, close=100.4, volume=1.0)
    evts = t._manage_position(bar)
    assert not any(e.event.value.startswith("CLOSE_") for e in evts)
    assert t._position is not None
    assert abs(t._position.stop_loss - 100.0) < 1e-9


def test_btc_opposite_under_min_hold_does_not_flatten(monkeypatch):
    monkeypatch.setenv("V5_BTC_REVERSAL_MIN_HOLD_BARS", "8")
    monkeypatch.setenv("V5_BTC_REVERSAL_FORCE_EXIT_MIN_HOLD_BARS", "20")
    monkeypatch.setenv("V5_COUNTER_TREND_BE_MIN_R", "0.3")
    _set_btc(monkeypatch, position="SHORT", direction="SHORT", bias="BEARISH")
    t = _trader()
    t._bar_idx = 103
    t._position = _long_pos(entry_bar=100, sl=99.0)
    bar = Bar(timestamp="1", open=100.0, high=100.1, low=99.7, close=99.8, volume=1.0)
    evts = t._manage_position(bar)
    assert not any(e.event == EventType.CLOSE_BTC_REVERSAL for e in evts)
    assert t._position is not None
    assert abs(t._position.stop_loss - 99.0) < 1e-9


def test_btc_opposite_hold8_underwater_still_waits(monkeypatch):
    monkeypatch.setenv("V5_BTC_REVERSAL_MIN_HOLD_BARS", "8")
    monkeypatch.setenv("V5_BTC_REVERSAL_FORCE_EXIT_MIN_HOLD_BARS", "20")
    _set_btc(monkeypatch, position="SHORT", direction="SHORT", bias="FLAT")
    t = _trader()
    t._bar_idx = 108
    t._position = _long_pos(entry_bar=100, sl=99.0)
    bar = Bar(timestamp="1", open=100.0, high=100.1, low=99.7, close=99.8, volume=1.0)
    evts = t._manage_position(bar)
    assert not any(e.event == EventType.CLOSE_BTC_REVERSAL for e in evts)
    assert t._position is not None


def test_btc_label_opposite_hold20_does_not_flatten(monkeypatch):
    """旧语义：标签相反 + hold20 = 全平。新语义：没有急反事实不得平。"""
    monkeypatch.setenv("V5_BTC_REVERSAL_MIN_HOLD_BARS", "8")
    monkeypatch.setenv("V5_BTC_REVERSAL_FORCE_EXIT_MIN_HOLD_BARS", "20")
    _set_btc(monkeypatch, position="SHORT", direction="SHORT", bias="FLAT")
    t = _trader()
    t._bar_idx = 120
    t._position = _long_pos(entry_bar=100, sl=99.0)
    bar = Bar(timestamp="1", open=100.0, high=100.1, low=99.7, close=99.8, volume=1.0)
    evts = t._manage_position(bar)
    assert not any(e.event == EventType.CLOSE_BTC_REVERSAL for e in evts)
    assert t._position is not None


def test_extreme_adverse_shock_reversal_full_close(monkeypatch):
    from engine.btc_shock_reversal import (
        BtcShockSnapshot,
        DIR_DOWN,
        DIR_UP,
        EVT_REV_DOWN,
        LEVEL_EXTREME,
    )

    mgr = BtcShockReversalManager.get()
    mgr._snap = BtcShockSnapshot(
        score=84.0,
        level=LEVEL_EXTREME,
        event=EVT_REV_DOWN,
        shock_dir=DIR_DOWN,
        pre_dir=DIR_UP,
        move_180s=-0.006,
        volume_ratio=2.7,
        breadth=0.81,
        vw_breadth=0.86,
    )
    _set_btc(monkeypatch, position="NONE", direction="LONG", bias="BULLISH")
    t = _trader()
    t._bar_idx = 120
    t._position = _long_pos(entry_bar=100, sl=99.0)
    bar = Bar(timestamp="1", open=100.0, high=100.1, low=99.7, close=99.8, volume=1.0)
    evts = t._manage_position(bar)
    assert any(e.event == EventType.CLOSE_BTC_REVERSAL for e in evts)


def test_with_trend_skips_profit_lock_trail_hit(monkeypatch):
    monkeypatch.setattr("engine.trader.hold_with_trend", lambda side, **kw: True)
    t = _trader()
    t._bar_idx = 110
    pos = _long_pos(entry_bar=100, sl=100.35)
    pos.best_r = 0.51
    pos.initial_stop_loss = 99.0
    t._position = pos
    bar = Bar(timestamp="1", open=100.4, high=100.6, low=100.30, close=100.55, volume=1.0)
    evts = t._manage_position(bar)
    assert not any(e.event in {EventType.CLOSE_TRAIL, EventType.CLOSE_STOP} for e in evts)
    assert t._position is not None


def test_with_trend_skips_max_hold_timeout(monkeypatch):
    monkeypatch.setattr("engine.trader.hold_with_trend", lambda side, **kw: True)
    t = _trader()
    t.max_hold_bars = 5
    t._bar_idx = 110
    t._position = _long_pos(entry_bar=100, sl=99.0)
    bar = Bar(timestamp="1", open=100.0, high=100.2, low=99.8, close=100.1, volume=1.0)
    evts = t._manage_position(bar)
    assert not any(e.event == EventType.CLOSE_TIMEOUT for e in evts)
    assert t._position is not None


def test_runtime_pin_includes_reversal_keys():
    from engine.live.runtime_pin import LIVE_PINNED_KEYS

    assert "V5_BTC_REVERSAL_MIN_HOLD_BARS" in LIVE_PINNED_KEYS
    assert "V5_BTC_REVERSAL_FORCE_EXIT_MIN_HOLD_BARS" in LIVE_PINNED_KEYS
    assert "V5_COUNTER_TREND_BE_MIN_R" in LIVE_PINNED_KEYS
    assert "V5_BTC_SHOCK_REVERSAL_ENABLE" in LIVE_PINNED_KEYS
    assert "V5_BTC_SHOCK_ABS_FLOOR" in LIVE_PINNED_KEYS
