"""Candidate discount marks follow one candidate, including reload and restore."""
from __future__ import annotations

import time

import pytest

from engine.live.confirm_queue import restore_into_trader, upsert_from_trader
from engine.live.mr_cluster import unit_risk_usd
from engine.orthogonal.directional_guard import apply_open_risk_once
from engine.trader import OpenPosition, Side, V4LiveTrader


def _trader() -> V4LiveTrader:
    t = V4LiveTrader(
        coin="ETH",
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
    )
    t._bar_idx = 4
    t._cur_ts_ms = 1_700_000_000_000
    t._signal_entry_mode = "MR_EDGE"
    t._p0_aligned_mr = False
    return t


@pytest.fixture
def _quiet_arm(monkeypatch):
    monkeypatch.setattr("engine.orthogonal.runtime.last_portfolio_decision", lambda: None)
    monkeypatch.setattr("engine.live.confirm_queue.upsert_from_trader", lambda *a, **k: None)


def test_new_trader_starts_without_a_fill_mark():
    t = _trader()
    assert t._pending_rs_fill is False
    assert t._pending_sizing_source == ""


def test_fill_mark_does_not_survive_into_the_next_ordinary_candidate(_quiet_arm):
    t = _trader()
    t._pending_rs_fill = True
    t._pending_sizing_source = "P0_ALIGNED_MR"
    t._pending_entry_source = "P0_ALIGNED_MR"
    t._clear_pending()
    t._arm_pending(Side.LONG)
    assert t._pending_signal_bar >= 0
    assert t._pending_rs_fill is False
    assert t._pending_sizing_source == ""
    assert t._pending_entry_source == "MR_EDGE"


def test_aligned_fill_then_native_is_not_still_discounted(_quiet_arm, monkeypatch):
    monkeypatch.setenv("V5_LIVE_RISK_PCT", "0.02")
    monkeypatch.setenv("V5_P0_ALIGNED_MR_SIZE_MULT", "0.5")
    monkeypatch.setenv("V5_RS_FILL_RISK_MULT", "0.5")
    t = _trader()
    t._pending_rs_fill = True
    t._pending_sizing_source = "P0_ALIGNED_MR"
    t._pending_entry_source = "P0_ALIGNED_MR"
    t._clear_pending(stage="EXPIRED")
    t._arm_pending(Side.LONG)
    cap = apply_open_risk_once(unit_risk_usd(200.0), {
        "entry_mode": t._pending_entry_mode,
        "entry_source": t._pending_entry_source,
        "sizing_source": t._pending_sizing_source,
        "rs_fill": t._pending_rs_fill,
    })
    assert cap == pytest.approx(4.0)


def test_reject_then_new_candidate_drops_the_fill_mark(_quiet_arm):
    t = _trader()
    t._pending_signal_bar = 1
    t._pending_stage = "CREATED"
    t._pending_rs_fill = True
    t._pending_sizing_source = "P0_ALIGNED_MR"
    t._position = OpenPosition(
        side=Side.LONG,
        entry_bar=1,
        entry_price=100.0,
        entry_price_raw=100.0,
        stop_loss=99.0,
        risk_distance=1.0,
        confirmed=False,
    )
    t.abort_open()
    assert t._pending_rs_fill is False
    t._arm_pending(Side.LONG)
    assert t._pending_rs_fill is False
    assert t._pending_sizing_source == ""


def test_same_candidate_keeps_its_discount_while_waiting_or_suspended(_quiet_arm):
    t = _trader()
    t._arm_pending(Side.LONG)
    t._pending_rs_fill = True
    t._pending_sizing_source = "P0_ALIGNED_MR"
    t._pending_entry_source = "P0_ALIGNED_MR"
    t._pending_stage = "WAITING"
    t._arm_pending(Side.LONG)
    assert t._pending_rs_fill is True
    t._pending_stage = "SUSPENDED"
    t._arm_pending(Side.LONG)
    assert t._pending_rs_fill is True
    assert t._pending_sizing_source == "P0_ALIGNED_MR"


def test_copy_restore_and_second_restore_keep_one_discount(tmp_path, monkeypatch):
    monkeypatch.setenv("V5_LIVE_RISK_PCT", "0.02")
    monkeypatch.setenv("V5_P0_ALIGNED_MR_SIZE_MULT", "0.5")
    monkeypatch.setenv("V5_RS_FILL_RISK_MULT", "0.5")
    src = _trader()
    src._pending_signal_bar = 1
    src._pending_signal_id = "ETHUSDT|MR|1|LONG|mr-4h-edge-v5"
    src._pending_signal_side = Side.LONG
    src._pending_stage = "CONFIRMED"
    src._pending_entry_mode = "MR_EDGE"
    src._pending_entry_source = "P0_ALIGNED_MR"
    src._pending_sizing_source = "P0_ALIGNED_MR"
    src._pending_rs_fill = True
    src._pending_created_at = time.time()
    src._pending_expires_at = time.time() + 10_000
    src._pending_required_confirm_bars = 1
    src._pending_confirm_count = 1

    copied = _trader()
    copied.copy_pending_from(src)
    assert copied._pending_rs_fill is True
    assert copied._pending_sizing_source == "P0_ALIGNED_MR"

    upsert_from_trader(src, tmp_path)
    first = _trader()
    first._pending_signal_bar = -1
    first._position = None
    assert restore_into_trader(first, symbol="ETHUSDT", state_dir=tmp_path) is not None
    second = _trader()
    second._pending_signal_bar = -1
    second._position = None
    assert restore_into_trader(second, symbol="ETHUSDT", state_dir=tmp_path) is not None

    def cap(trader):
        return apply_open_risk_once(unit_risk_usd(200.0), {
            "entry_mode": "MR_EDGE",
            "entry_source": trader._pending_entry_source,
            "sizing_source": trader._pending_sizing_source,
            "rs_fill": trader._pending_rs_fill,
        })

    assert cap(copied) == pytest.approx(1.0)
    assert cap(first) == pytest.approx(cap(copied))
    assert cap(second) == pytest.approx(cap(copied))
