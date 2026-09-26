"""P0 directional defense: form on 24h, change on 4h / 1% retrace. No TREND grant."""
from __future__ import annotations

import pytest

from engine.orthogonal.directional_guard import (
    ALIGNED_MR_MODE,
    GUARD_DOWN,
    GUARD_OFF,
    GUARD_UP,
    DirectionalGuardManager,
    GuardEvidence,
    GuardSnapshot,
    check_open,
    try_aligned_mr_side,
)


@pytest.fixture(autouse=True)
def _reset_guard(monkeypatch):
    monkeypatch.setenv("V5_P0_BTC_RET_MIN", "0.01")
    monkeypatch.setenv("V5_P0_BTC_ALIGN_SHARE", "0.60")
    monkeypatch.setenv("V5_P0_BTC_ALIGN_UNIVERSE", "24")
    monkeypatch.setenv("V5_P0_RETRACE_MIN", "0.01")
    DirectionalGuardManager.reset()
    yield
    DirectionalGuardManager.reset()


def _down_ev(**kw) -> GuardEvidence:
    base = dict(
        n_valid=24, n_up=0, n_down=24, n_neutral=0,
        median_ret=-0.03, fresh=True, btc_trend="NONE",
        core_up=0, core_down=3, core_known=3,
        btc_ret_4h=-0.02, btc_ret_8h=-0.025, btc_ret_24h=-0.027,
        btc_last=75700.0, btc_low_24h=75600.0,
    )
    base.update(kw)
    return GuardEvidence(**base)


def _arm(ev: GuardEvidence, n: int = 2):
    mgr = DirectionalGuardManager.get()
    snap = None
    for _ in range(n):
        snap = mgr.note_window(ev)
    return snap


def test_24h_all_red_with_4h_down_forms_down_not_trend():
    snap = _arm(_down_ev())
    assert snap.guard_state == GUARD_DOWN
    assert snap.blocked_side == "LONG"
    assert snap.grants_trend_entry is False


def test_4h_still_down_keeps_down_even_at_24h_low():
    _arm(_down_ev(btc_last=75660.0, btc_low_24h=75660.0))
    snap = DirectionalGuardManager.get().note_window(
        _down_ev(btc_last=75650.0, btc_low_24h=75650.0, btc_ret_4h=-0.018, btc_ret_24h=-0.028)
    )
    assert snap.guard_state == GUARD_DOWN
    assert "SLOW_CLOCK" not in (snap.lock_reason or "")


def test_24h_all_red_keeps_down_when_4h_turns_without_1pct_reverse():
    _arm(_down_ev())
    assert DirectionalGuardManager.get().snapshot().guard_state == GUARD_DOWN
    turning = _down_ev(
        n_up=0, n_down=24,
        btc_ret_24h=-0.024,
        btc_ret_4h=0.012,
        btc_ret_8h=0.004,
        btc_last=76180.0,
        btc_low_24h=75600.0,
    )
    snap = None
    for _ in range(2):
        snap = DirectionalGuardManager.get().note_window(turning)
    assert snap.guard_state == GUARD_DOWN
    assert snap.grants_trend_entry is False


def test_1pct_bounce_from_down_low_unblocks_even_if_24h_still_red():
    _arm(_down_ev(btc_last=75560.0, btc_low_24h=75560.0, btc_ret_4h=-0.02))
    bounce = _down_ev(
        n_up=2, n_down=22,
        btc_ret_24h=-0.022,
        btc_ret_4h=-0.004,
        btc_last=76320.0,
        btc_low_24h=75560.0,
    )
    snap = None
    for _ in range(2):
        snap = DirectionalGuardManager.get().note_window(bounce)
    assert snap.guard_state == GUARD_OFF
    assert snap.invalidated_side == "DOWN"
    snap = DirectionalGuardManager.get().note_window(bounce)
    assert snap.guard_state == GUARD_OFF


def test_half_pct_bounce_with_4h_still_down_keeps_block():
    _arm(_down_ev(btc_last=75560.0, btc_low_24h=75560.0))
    snap = DirectionalGuardManager.get().note_window(
        _down_ev(btc_last=75937.0, btc_low_24h=75560.0, btc_ret_4h=-0.015, btc_ret_24h=-0.026)
    )
    assert snap.guard_state == GUARD_DOWN


def test_broken_directional_premise_allows_with_lean_mr_and_aligned(monkeypatch):
    monkeypatch.setenv("V5_P0_DIRECTIONAL_GUARD", "1")
    monkeypatch.setenv("V5_P0_ALIGNED_MR", "1")
    mgr = DirectionalGuardManager.get()
    mgr._last = GuardSnapshot(
        market_direction="UP",
        guard_state=GUARD_UP,
        blocked_side="SHORT",
        block_reason="MR_PREMISE_BROKEN(BOUNDARY_WALK_UP)",
        mr_premise="BROKEN",
        mr_lean="UP",
        mr_long_permission="ALLOW",
        mr_short_permission="DENY",
    )
    monkeypatch.setattr(
        "engine.orthogonal.directional_guard._coin_state_for", lambda _coin: "UP"
    )

    assert try_aligned_mr_side(
        close=99.0, h4=101.0, l4=90.0, edge_thr=0.005, coin="ETH"
    ) == "LONG"
    assert check_open(
        side="LONG", engine_source="MR", entry_mode=ALIGNED_MR_MODE
    )[0] is True
    assert check_open(side="LONG", engine_source="MR", entry_mode="MR_EDGE")[0] is True
    ok_s, why_s = check_open(
        side="SHORT", engine_source="MR", entry_mode=ALIGNED_MR_MODE
    )
    assert ok_s is True
    assert "P0_COUNTER_TREND" in why_s


def test_broken_mr_premise_does_not_veto_authorized_with_direction_trend(monkeypatch):
    monkeypatch.setenv("V5_P0_DIRECTIONAL_GUARD", "1")
    mgr = DirectionalGuardManager.get()
    mgr._last = GuardSnapshot(
        market_direction="UP",
        guard_state=GUARD_UP,
        blocked_side="BOTH",
        block_reason="MR_PREMISE_BROKEN(M15_GRIND_UP)",
        mr_premise="BROKEN",
        mr_lean="UP",
        grants_trend_entry=False,
        trend_long_permission="DENY",
        trend_short_permission="DENY",
    )

    ok_l, why_l = check_open(
        side="LONG", engine_source="TREND", entry_mode="FAST_PROBE"
    )
    assert ok_l is False
    assert "TREND_PERMISSION_DENIED" in why_l
    ok_s, why_s = check_open(
        side="SHORT", engine_source="TREND", entry_mode="FAST_PROBE"
    )
    assert ok_s is False
    assert "TREND_PERMISSION_DENIED" in why_s
    ok_mr, why_mr = check_open(side="SHORT", engine_source="MR", entry_mode="MR_EDGE")
    assert ok_mr is True
    assert "P0_COUNTER_TREND" in why_mr

    mgr._last = GuardSnapshot(
        market_direction="UP",
        guard_state=GUARD_UP,
        blocked_side="BOTH",
        block_reason="MR_PREMISE_BROKEN(M15_GRIND_UP)",
        mr_premise="BROKEN",
        mr_lean="UP",
        grants_trend_entry=True,
        rev_grade="STRONG",
        strong_side="UP",
        trend_long_permission="DENY",
    )
    ok_strong, why_strong = check_open(
        side="LONG", engine_source="TREND", entry_mode="FAST_PROBE"
    )
    assert ok_strong is False
    assert "TREND_PERMISSION_DENIED" in why_strong
    assert "DIRECTIONAL_DENY" in why_strong


def test_lean_down_allows_counter_long_not_ban(monkeypatch):
    monkeypatch.setenv("V5_P0_DIRECTIONAL_GUARD", "1")
    mgr = DirectionalGuardManager.get()
    mgr._last = GuardSnapshot(
        market_direction="UP",
        guard_state=GUARD_UP,
        blocked_side="LONG",
        block_reason="LEAN_DOWN",
        mr_premise="WEAK",
        mr_lean="DOWN",
        mr_long_permission="DENY",
        mr_short_permission="ALLOW",
    )
    ok, reason = check_open(side="LONG", engine_source="TREND", entry_mode="FAST_PROBE")
    assert ok is False
    assert "TREND_PERMISSION_DENIED" in reason
    ok_mr, why_mr = check_open(side="LONG", engine_source="MR", entry_mode="MR_EDGE")
    assert ok_mr is True
    assert "P0_COUNTER_TREND" in why_mr
    ok_s, _ = check_open(side="SHORT", engine_source="MR", entry_mode="MR_EDGE")
    assert ok_s is True


def test_open_follows_turn_not_stale_24h_lean(monkeypatch):
    monkeypatch.setenv("V5_P0_DIRECTIONAL_GUARD", "1")
    monkeypatch.setattr(
        "engine.orthogonal.directional_guard.live_open_bias_side",
        lambda: "UP",
    )
    mgr = DirectionalGuardManager.get()
    mgr._last = GuardSnapshot(
        market_direction="DOWN",
        guard_state=GUARD_OFF,
        blocked_side="LONG",
        block_reason="MR_PREMISE_WEAK(PROPAGATION_24H_DOWN)",
        mr_premise="WEAK",
        mr_lean="DOWN",
        mr_long_permission="DENY",
        mr_short_permission="ALLOW",
        trend_long_permission="DENY",
        trend_short_permission="DENY",
    )
    ok_s, why_s = check_open(side="SHORT", engine_source="MR", entry_mode="MR_EDGE")
    assert ok_s is False
    assert "OPEN_FOLLOWS_TURN" in why_s
    ok_l, why_l = check_open(side="LONG", engine_source="MR", entry_mode="MR_EDGE")
    assert ok_l is True
    assert "OPEN_FOLLOWS_TURN" in why_l
    ok_tr, why_tr = check_open(side="LONG", engine_source="TREND", entry_mode="FAST_PROBE")
    assert ok_tr is False
    assert "TREND_PERMISSION_DENIED" in why_tr
