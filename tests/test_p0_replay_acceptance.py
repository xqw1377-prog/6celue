"""Restart-before-acceptance scenes for P0 directional defense."""
from __future__ import annotations

from pathlib import Path

import pytest

from engine.orthogonal.directional_guard import (
    GUARD_DOWN,
    GUARD_LOCK,
    GUARD_OFF,
    GUARD_STALE,
    GUARD_UP,
    DirectionalGuardManager,
    GuardEvidence,
    check_open,
)
from engine.orthogonal.p0_acceptance import ReplaySignal, score_replay
from engine.trend_continuation_engine import STAGE_BREAKOUT, TrendContinuationEngine


@pytest.fixture(autouse=True)
def _reset():
    DirectionalGuardManager.reset()
    yield
    DirectionalGuardManager.reset()


def _down(**kw) -> GuardEvidence:
    base = dict(
        n_valid=24, n_up=4, n_down=20, n_neutral=0,
        median_ret=-0.012, fresh=True, btc_trend="NONE",
        core_up=0, core_down=3, core_known=3,
        btc_ret_4h=-0.02, btc_ret_24h=-0.027, btc_last=75700.0,
    )
    base.update(kw)
    return GuardEvidence(**base)


def _up(**kw) -> GuardEvidence:
    base = dict(
        n_valid=24, n_up=20, n_down=4, n_neutral=0,
        median_ret=0.012, fresh=True, btc_trend="NONE",
        core_up=3, core_down=0, core_known=3,
        btc_ret_4h=0.02, btc_ret_24h=0.027, btc_last=77000.0,
    )
    base.update(kw)
    return GuardEvidence(**base)


def _chop() -> GuardEvidence:
    return GuardEvidence(
        n_valid=24, n_up=11, n_down=11, n_neutral=2,
        median_ret=0.0004, fresh=True, btc_trend="NONE",
        core_up=1, core_down=1, core_known=3,
    )


def test_yesterday_grind_up_guard_before_harmful_short():
    # 3m windows. Guard ON at +6m; first harmful MR short at +30m.
    t0 = 1_000_000
    windows = [
        (t0, _chop()),
        (t0 + 180_000, _up()),
        (t0 + 360_000, _up()),  # ON
        (t0 + 540_000, _up()),
        (t0 + 1_800_000, _up()),
    ]
    signals = [
        ReplaySignal(ts_ms=t0 + 540_000, side="SHORT", harmful=True, pnl_if_filled=-12.0),
        ReplaySignal(ts_ms=t0 + 1_800_000, side="SHORT", harmful=True, pnl_if_filled=-40.0),
        ReplaySignal(ts_ms=t0 + 1_800_000, side="LONG", harmful=False),
    ]
    m = score_replay(windows, signals)
    assert m.first_guard_on_ms == t0 + 360_000
    assert m.guard_before_harmful_entry_minutes == pytest.approx(3.0)
    assert m.blocked_counter_mr_count == 2
    assert m.blocked_signal_counterfactual_pnl == pytest.approx(-52.0)
    DirectionalGuardManager.reset()
    mgr = DirectionalGuardManager.get()
    mgr.note_window(_up())
    mgr.note_window(_up())
    assert mgr.snapshot().guard_state == GUARD_UP
    ok_s, why_s = check_open(side="SHORT", engine_source="MR")
    assert ok_s is False
    assert "EXPLICIT_DIRECTIONAL_BAN" in why_s
    assert check_open(side="LONG", engine_source="MR")[0] is True


def test_today_grind_down_blocks_new_and_add_long():
    t0 = 2_000_000
    windows = [(t0, _down()), (t0 + 180_000, _down()), (t0 + 360_000, _down())]
    signals = [
        ReplaySignal(ts_ms=t0 + 360_000, side="LONG", engine="MR", harmful=True, pnl_if_filled=-25.0),
        ReplaySignal(ts_ms=t0 + 360_000, side="LONG", engine="MR", is_add=True, harmful=True, pnl_if_filled=-8.0),
        ReplaySignal(ts_ms=t0 + 360_000, side="SHORT", engine="MR", harmful=False),
    ]
    m = score_replay(windows, signals)
    assert m.extra["final"] == GUARD_DOWN
    assert m.blocked_counter_mr_count == 2
    assert m.blocked_signal_counterfactual_pnl == pytest.approx(-33.0)
    assert m.guard_before_harmful_entry_minutes == pytest.approx(3.0)


def test_true_chop_off_does_not_long_kill_mr():
    t0 = 3_000_000
    windows = [(t0 + i * 180_000, _chop()) for i in range(8)]
    signals = [
        ReplaySignal(ts_ms=t0 + 180_000 * i, side=side, in_range=True)
        for i in range(2, 8)
        for side in ("LONG", "SHORT")
    ]
    m = score_replay(windows, signals, range_start_ms=t0, range_end_ms=t0 + 180_000 * 8)
    assert m.extra["final"] == GUARD_OFF
    assert m.false_block_duration_in_range == pytest.approx(0.0)
    DirectionalGuardManager.reset()
    mgr = DirectionalGuardManager.get()
    for _ in range(3):
        mgr.note_window(_chop())
    assert mgr.snapshot().guard_state == GUARD_OFF
    assert check_open(side="LONG", engine_source="MR")[0] is True
    assert check_open(side="SHORT", engine_source="MR")[0] is True


def test_incomplete_shock_does_not_lock_or_change_down():
    t0 = 4_000_000
    windows = [
        (t0, _down()),
        (t0 + 180_000, _down()),
        (t0 + 360_000, _down(shock_dir="UP", shock_level="CONFIRMED")),
        (t0 + 540_000, _down(shock_dir="UP", shock_level="CONFIRMED")),
    ]
    m = score_replay(windows, [])
    assert m.first_lock_ms is None
    assert m.extra["final"] == GUARD_DOWN
    DirectionalGuardManager.reset()
    mgr = DirectionalGuardManager.get()
    mgr.note_window(_down())
    mgr.note_window(_down())
    snap = mgr.note_window(_down(shock_dir="UP", shock_level="CONFIRMED"))
    assert snap.guard_state == GUARD_DOWN
    ok_t, why_t = check_open(side="SHORT", engine_source="TREND")
    assert ok_t is False
    assert "TREND_PERMISSION_DENIED" in why_t
    ok_l, why_l = check_open(side="LONG", engine_source="MR")
    assert ok_l is False
    assert "EXPLICIT_DIRECTIONAL_BAN" in why_l


def test_clear_3m_reverse_with_resonance_volume_unblocks_down():
    mgr = DirectionalGuardManager.get()
    mgr.note_window(_down())
    mgr.note_window(_down())
    snap = mgr.note_window(_down(
        shock_dir="UP",
        shock_level="CONFIRMED",
        shock_event="SHOCK_REVERSAL_UP",
        shock_move_180s=0.006,
        shock_breadth=0.72,
        shock_vol_ratio=1.4,
    ))
    assert snap.guard_state == GUARD_OFF
    assert snap.invalidated_side == "DOWN"


def test_2054_late_bars_path_does_not_fire(monkeypatch):
    monkeypatch.setenv("V5_TREND_LATE_BARS", "0")
    monkeypatch.setenv("V5_TREND_PB_ATR", "2.0")
    eng = TrendContinuationEngine()
    sig = None
    for i in range(1, 12):
        _st, sig = eng.on_bar(
            regime="STRONG_DOWN", bar_idx=i,
            open_=100, high=101, low=98.5, close=99.0,
            ema50=102.0, ema200=104.0, atr=1.0, vol_ratio=1.2,
            htf_ema20=103.0, htf_ema50=104.0, htf_atr=2.0,
        )
    assert sig is None
    assert eng.state.stage == STAGE_BREAKOUT


def test_stale_fail_closed_counts():
    t0 = 5_000_000
    windows = [
        (t0, GuardEvidence(n_valid=10, n_down=8, n_up=2, fresh=True)),
        (t0 + 180_000, GuardEvidence(n_valid=24, n_down=20, n_up=4, median_ret=-0.01, fresh=False)),
    ]
    signals = [
        ReplaySignal(ts_ms=t0, side="LONG", harmful=True),
        ReplaySignal(ts_ms=t0 + 180_000, side="SHORT", harmful=True),
    ]
    m = score_replay(windows, signals)
    assert m.stale_fail_closed_count == 2
    assert m.extra["final"] == GUARD_STALE


def test_config_zeros_do_not_restore_defaults(monkeypatch):
    text = Path("scripts/start_live14.ps1").read_text(encoding="utf-8")
    assert '$env:V5_TREND_LATE_BARS = "0"' in text
    assert '$env:V5_TREND_ATTACK_LEV_ENABLE = "0"' in text
    from engine.trend_continuation_engine import _env_float
    monkeypatch.setenv("V5_TREND_LATE_BARS", "0")
    assert int(_env_float("V5_TREND_LATE_BARS", 80)) == 0
    from engine.capital_opportunity import p0_trend_leverage_cap
    monkeypatch.setenv("V5_P0_DIRECTIONAL_GUARD", "1")
    monkeypatch.setenv("V5_P0_TREND_LEV_CAP", "5")
    monkeypatch.setenv("V5_OPEN_MIN_LEVERAGE", "0")
    assert p0_trend_leverage_cap() == 5


def test_bypass_surface_fast_reentry_add_setup():
    import inspect
    from engine.live.agent import V5TradingAgent
    pre = (
        inspect.getsource(V5TradingAgent._pre_open_checks)
        + inspect.getsource(V5TradingAgent._pre_open_checks_inner)
    )
    handle = inspect.getsource(V5TradingAgent._handle_open)
    sizing = inspect.getsource(V5TradingAgent._phase_open_sizing_and_preflight)
    assert "check_open" in pre
    assert pre.find("check_open") < pre.find("decision_authorizes_trend_open")
    assert "_pre_open_checks" in handle
    assert "p0_trend_leverage_cap" in sizing
    assert "check_trend_invalidation" in pre
    # FAST_PROBE / TREND_ENGINE both go through _handle_open.
    assert "await self._handle_open(evt)" in inspect.getsource(V5TradingAgent.try_major_trend_fast_probe)
    assert "await self._handle_open(evt)" in inspect.getsource(V5TradingAgent.try_trend_engine_entry)
    # symbol setup skip does not skip per-open set_leverage
    assert "set_leverage" in inspect.getsource(V5TradingAgent._phase_open_sizing_and_preflight)
