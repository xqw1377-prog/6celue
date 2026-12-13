"""BTC 1h consecutive clock: major / small / chop / 24h-line break + volume."""
from __future__ import annotations

from engine.orthogonal.btc_h1_clock import H1Bar, clock_from_bars, resample_h1
from engine.orthogonal.directional_guard import (
    GUARD_DOWN,
    GUARD_OFF,
    GUARD_UP,
    DirectionalGuardManager,
    GuardEvidence,
)


def _hours_down(n: int = 12, start: float = 77000.0, vol: float = 100.0) -> list[H1Bar]:
    out: list[H1Bar] = []
    px = start
    for i in range(n):
        o = px
        c = px - 80.0
        out.append(H1Bar(ts_ms=i * 3_600_000, open=o, high=o + 10, low=c - 10, close=c, volume=vol))
        px = c
    return out


def test_eight_consecutive_down_hours_is_major(monkeypatch):
    monkeypatch.setenv("V5_P0_H1_MAJOR_STREAK", "8")
    clk = clock_from_bars(_hours_down(12))
    assert clk.major == "DOWN"
    assert clk.h1_streak >= 8


def test_three_of_last_four_hours_is_small(monkeypatch):
    monkeypatch.setenv("V5_P0_H1_SMALL_STREAK", "3")
    hours = _hours_down(4)
    clk = clock_from_bars(hours)
    assert clk.small == "DOWN"


def test_3m_zigzag_inside_4h_is_chop():
    rows = []
    px = 76000.0
    for i in range(80):
        d = 40.0 if i % 2 == 0 else -40.0
        o = px
        c = px + d
        rows.append((i * 180_000, o, max(o, c), min(o, c), c, 10.0))
        px = c
    clk = clock_from_bars(_hours_down(3, vol=10.0), ohlcv_3m=rows)
    assert clk.chop_4h is True


def test_h1_break_plus_volume_unblocks_down(monkeypatch):
    monkeypatch.setenv("V5_P0_H1_MAJOR_STREAK", "8")
    monkeypatch.setenv("V5_P0_H1_VOL_EXPAND", "1.3")
    monkeypatch.setenv("V5_P0_BTC_RET_MIN", "0.01")
    DirectionalGuardManager.reset()
    formed = GuardEvidence(
        n_valid=24, n_up=0, n_down=24, n_neutral=0,
        median_ret=-0.03, fresh=True,
        btc_ret_4h=-0.02, btc_ret_24h=-0.027,
        btc_last=75600.0, btc_low_24h=75500.0,
        h1_major="DOWN", h1_small="DOWN", h1_streak=10,
    )
    mgr = DirectionalGuardManager.get()
    for _ in range(2):
        mgr.note_window(formed)
    assert mgr.snapshot().guard_state == GUARD_DOWN
    brk = GuardEvidence(
        n_valid=24, n_up=2, n_down=22, n_neutral=0,
        median_ret=-0.02, fresh=True,
        btc_ret_4h=-0.004, btc_ret_24h=-0.02,
        btc_last=76100.0, btc_low_24h=75500.0,
        h1_major="DOWN", h1_small="NONE", h1_streak=8,
        h1_break="UP", h1_vol_expand=True, h1_vol_ratio=1.8,
        h1_last_ret=0.012,
    )
    snap = mgr.note_window(brk)
    assert snap.guard_state == GUARD_OFF
    assert snap.invalidated_side == "DOWN"
    assert snap.grants_trend_entry is False
    DirectionalGuardManager.reset()


def test_chop_without_major_does_not_arm_from_24h_all_red():
    DirectionalGuardManager.reset()
    ev = GuardEvidence(
        n_valid=24, n_up=0, n_down=24, n_neutral=0,
        median_ret=-0.03, fresh=True,
        btc_ret_4h=-0.02, btc_ret_24h=-0.03,
        btc_last=75600.0,
        chop_4h=True, h1_major="NONE", h1_small="NONE",
    )
    mgr = DirectionalGuardManager.get()
    snap = None
    for _ in range(3):
        snap = mgr.note_window(ev)
    assert snap.guard_state != GUARD_DOWN
    assert snap.guard_state == GUARD_OFF
    assert snap.mr_premise == "BROKEN"
    assert snap.blocked_side == "LONG"
    assert snap.mr_short_permission == "ALLOW"
    assert snap.grants_trend_entry is False
    DirectionalGuardManager.reset()


def test_chop_does_not_wipe_small_hour_trend():
    DirectionalGuardManager.reset()
    ev = GuardEvidence(
        n_valid=24, n_up=0, n_down=24, n_neutral=0,
        median_ret=-0.03, fresh=True,
        btc_ret_4h=0.004, btc_ret_24h=-0.03,
        btc_last=75800.0,
        chop_4h=True, h1_major="NONE", h1_small="UP",
    )
    mgr = DirectionalGuardManager.get()
    snap = None
    for _ in range(3):
        snap = mgr.note_window(ev)
    # BTC 4h up beats a red 24h tape for the MR side; still no GUARD_UP.
    assert snap.guard_state != GUARD_UP
    assert snap.guard_state == GUARD_OFF
    assert snap.blocked_side == "SHORT"
    assert snap.mr_long_permission == "ALLOW"
    assert snap.grants_trend_entry is False
    DirectionalGuardManager.reset()


def test_small_trend_drop_goes_off_not_lock_on_24h_red():
    DirectionalGuardManager.reset()
    formed = GuardEvidence(
        n_valid=24, n_up=0, n_down=24, n_neutral=0,
        median_ret=-0.03, fresh=True,
        btc_ret_4h=0.004, btc_ret_24h=-0.03,
        btc_last=75800.0, btc_low_24h=75600.0,
        chop_4h=True, h1_major="NONE", h1_small="UP",
    )
    mgr = DirectionalGuardManager.get()
    for _ in range(3):
        mgr.note_window(formed)
    assert mgr.snapshot().guard_state == GUARD_OFF
    dropped = GuardEvidence(
        n_valid=24, n_up=0, n_down=24, n_neutral=0,
        median_ret=-0.03, fresh=True,
        btc_ret_4h=0.004, btc_ret_24h=-0.03,
        btc_last=75700.0, btc_low_24h=75600.0,
        chop_4h=True, h1_major="NONE", h1_small="NONE",
    )
    snap = None
    for _ in range(3):
        snap = mgr.note_window(dropped)
    assert snap.guard_state == GUARD_OFF
    assert snap.blocked_side == "SHORT"
    assert snap.mr_long_permission == "ALLOW"
    assert snap.grants_trend_entry is False
    assert snap.trend_long_permission == "DENY"
    assert snap.trend_short_permission == "DENY"
    DirectionalGuardManager.reset()


def test_btc_narrow_range_does_not_arm_up_against_alt_red_book():
    """BTC chop + alt 24h pullback: never DIRECTIONAL_UP, and 24h picks no side."""
    DirectionalGuardManager.reset()
    ev = GuardEvidence(
        n_valid=24, n_up=2, n_down=22, n_neutral=0,
        median_ret=-0.034, fresh=True,
        btc_ret_4h=0.001, btc_ret_8h=0.0027, btc_ret_18h=-0.0048, btc_ret_24h=-0.0094,
        btc_last=80615.0,
        chop_4h=True, h1_major="NONE", h1_small="UP",
    )
    mgr = DirectionalGuardManager.get()
    snap = None
    for _ in range(3):
        snap = mgr.note_window(ev)
    assert snap.guard_state != GUARD_UP
    assert snap.blocked_side == "NONE"
    assert snap.mr_short_permission == "ALLOW"
    assert snap.mr_long_permission == "ALLOW"
    DirectionalGuardManager.reset()


def test_resample_drops_forming_hour():
    rows = []
    for h in range(5):
        for m in range(20):
            ts = h * 3_600_000 + m * 180_000
            px = 77000.0 - h * 50 - m
            rows.append((ts, px, px + 1, px - 1, px - 0.5, 1.0))
    bars = resample_h1(rows)
    assert len(bars) == 4
