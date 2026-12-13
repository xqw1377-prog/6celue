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
    first_screen_payload,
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


def test_confirmed_breadth_reversal_releases_stale_down_guard_in_chop():
    _arm(_down_ev())
    rebound = _down_ev(
        n_up=17,
        n_down=7,
        median_ret=0.0057,
        btc_ret_4h=0.0008,
        btc_ret_8h=0.0011,
        btc_ret_24h=0.0033,
        btc_last=75700.0,
        btc_low_24h=75600.0,
        chop_4h=True,
        h1_major="NONE",
        h1_small="NONE",
    )
    first = DirectionalGuardManager.get().note_window(rebound)
    assert first.guard_state == GUARD_DOWN
    assert first.lock_reason == "BREADTH_REVERSED_UP"
    second = DirectionalGuardManager.get().note_window(rebound)
    assert second.guard_state == GUARD_OFF
    assert second.invalidated_side == "DOWN"
    assert second.grants_trend_entry is False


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
    assert ok_s is False
    assert "EXPLICIT_DIRECTIONAL_BAN" in why_s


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
    assert ok_mr is False
    assert "EXPLICIT_DIRECTIONAL_BAN" in why_mr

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


def test_24h_sign_does_not_rewrite_the_live_bias(monkeypatch):
    """A still-red 24h tape does not turn a live UP bias back into shorts."""
    monkeypatch.setenv("V5_P0_DIRECTIONAL_GUARD", "1")
    monkeypatch.setattr(
        "engine.orthogonal.directional_guard.live_open_bias_side",
        lambda: "UP",
    )
    mgr = DirectionalGuardManager.get()
    mgr._last = GuardSnapshot(
        guard_state=GUARD_OFF,
        blocked_side="LONG",
        block_reason="MR_PREMISE_BROKEN(PROPAGATION_24H_DOWN)",
        mr_premise="BROKEN",
        mr_lean="DOWN",
        mr_long_permission="DENY",
        mr_short_permission="ALLOW",
        trend_long_permission="DENY",
        trend_short_permission="DENY",
        btc_ret_24h=-0.0223,
        btc_ret_4h=-0.0063,
    )
    ok_l, why_l = check_open(side="LONG", engine_source="MR", entry_mode="MR_EDGE")
    assert ok_l is True
    assert "OPEN_FOLLOWS_TURN" in why_l
    ok_s, why_s = check_open(side="SHORT", engine_source="MR", entry_mode="MR_EDGE")
    assert ok_s is False
    assert "OPEN_FOLLOWS_TURN" in why_s


def test_live_down_bias_cannot_override_explicit_long_ban(monkeypatch):
    """DIRECTIONAL_DOWN bans the fade long. The with-turn short stays open."""
    monkeypatch.setenv("V5_P0_DIRECTIONAL_GUARD", "1")
    monkeypatch.setattr(
        "engine.orthogonal.directional_guard.live_open_bias_side",
        lambda: "DOWN",
    )
    DirectionalGuardManager.get()._last = GuardSnapshot(
        market_direction="DOWN",
        guard_state=GUARD_DOWN,
        blocked_side="LONG",
        block_reason="DIRECTIONAL_DOWN_BLOCK_MR_LONG",
        mr_premise="VALID",
        mr_lean="DOWN",
        mr_long_permission="DENY",
        mr_short_permission="ALLOW",
        trend_long_permission="DENY",
        trend_short_permission="DENY",
    )
    ok_l, why_l = check_open(side="LONG", engine_source="MR", entry_mode="MR_EDGE")
    assert ok_l is False, why_l
    assert "EXPLICIT_DIRECTIONAL_BAN" in why_l
    ok_s, why_s = check_open(side="SHORT", engine_source="MR", entry_mode="MR_EDGE")
    assert ok_s is True, why_s
    assert "OPEN_FOLLOWS_TURN" in why_s
    ok_tr, why_tr = check_open(
        side="SHORT", engine_source="TREND", entry_mode="FAST_PROBE"
    )
    assert ok_tr is False
    assert "TREND_PERMISSION_DENIED" in why_tr


def test_live_up_bias_cannot_override_explicit_short_ban(monkeypatch):
    """DIRECTIONAL_UP bans the fade short. The with-turn long stays open."""
    monkeypatch.setenv("V5_P0_DIRECTIONAL_GUARD", "1")
    monkeypatch.setattr(
        "engine.orthogonal.directional_guard.live_open_bias_side",
        lambda: "UP",
    )
    DirectionalGuardManager.get()._last = GuardSnapshot(
        market_direction="UP",
        guard_state=GUARD_UP,
        blocked_side="SHORT",
        block_reason="DIRECTIONAL_UP_BLOCK_MR_SHORT",
        mr_premise="VALID",
        mr_lean="UP",
        mr_long_permission="ALLOW",
        mr_short_permission="DENY",
        trend_long_permission="DENY",
        trend_short_permission="DENY",
    )
    ok_s, why_s = check_open(side="SHORT", engine_source="MR", entry_mode="MR_EDGE")
    assert ok_s is False, why_s
    assert "EXPLICIT_DIRECTIONAL_BAN" in why_s
    ok_l, why_l = check_open(side="LONG", engine_source="MR", entry_mode="MR_EDGE")
    assert ok_l is True, why_l
    assert "OPEN_FOLLOWS_TURN" in why_l
    ok_tr, why_tr = check_open(
        side="LONG", engine_source="TREND", entry_mode="FAST_PROBE"
    )
    assert ok_tr is False
    assert "TREND_PERMISSION_DENIED" in why_tr


def test_4h_reversal_book_does_not_advertise_short(monkeypatch):
    """MR with no bias is 4H reversal. The header must not stay 偏空·空可开."""
    monkeypatch.setenv("V5_P0_DIRECTIONAL_GUARD", "1")
    monkeypatch.setattr(
        "engine.orthogonal.directional_guard._book_is_4h_reversal",
        lambda: True,
    )
    monkeypatch.setattr(
        "engine.orthogonal.directional_guard.live_open_bias_side",
        lambda: "",
    )
    snap = DirectionalGuardManager.get().note_window(_down_ev(chop_4h=True))
    assert snap.mr_short_permission == "DENY"
    assert snap.mr_long_permission == "ALLOW"
    assert snap.blocked_side == "SHORT"
    assert snap.block_reason.startswith("ENGINE_4H_REVERSAL")
    ok_s, why_s = check_open(side="SHORT", engine_source="MR", entry_mode="MR_EDGE")
    assert ok_s is False
    assert "ENGINE_4H_REVERSAL" in why_s
    ok_l, _ = check_open(side="LONG", engine_source="MR", entry_mode="MR_EDGE")
    assert ok_l is True
    assert "空可开" not in first_screen_payload(snap)["动作"]


def test_impulse_4h_stall_does_not_grant_the_reverse_long(monkeypatch):
    """A down stall records the stop. It does not open a long through the ban."""
    monkeypatch.setenv("V5_P0_DIRECTIONAL_GUARD", "1")
    monkeypatch.setattr(
        "engine.orthogonal.directional_guard.live_open_bias_side",
        lambda: "DOWN",
    )
    DirectionalGuardManager.get()._last = GuardSnapshot(
        guard_state=GUARD_DOWN,
        blocked_side="SHORT",
        block_reason="IMPULSE_4H_REVERSAL(stalled=DOWN,24h=-0.0151,4h=0.0009)",
        mr_premise="WEAK",
        mr_lean="DOWN",
        mr_long_permission="ALLOW",
        mr_short_permission="DENY",
        trend_long_permission="DENY",
        trend_short_permission="DENY",
        btc_ret_24h=-0.0151,
        btc_ret_4h=0.0009,
    )
    ok_l, why_l = check_open(side="LONG", engine_source="MR", entry_mode="MR_EDGE")
    ok_s, why_s = check_open(side="SHORT", engine_source="MR", entry_mode="MR_EDGE")
    assert ok_l is False, why_l
    assert "EXPLICIT_DIRECTIONAL_BAN" in why_l
    assert ok_s is False
    assert "IMPULSE_4H_REVERSAL" in why_s


def test_impulse_4h_stall_does_not_grant_the_reverse_short(monkeypatch):
    """A rally stall records the stop. It does not open a short through the ban."""
    monkeypatch.setenv("V5_P0_DIRECTIONAL_GUARD", "1")
    monkeypatch.setattr(
        "engine.orthogonal.directional_guard.live_open_bias_side",
        lambda: "UP",
    )
    DirectionalGuardManager.get()._last = GuardSnapshot(
        guard_state=GUARD_UP,
        blocked_side="LONG",
        block_reason="IMPULSE_4H_REVERSAL(stalled=UP,24h=0.0210,4h=-0.0004)",
        mr_premise="WEAK",
        mr_lean="UP",
        mr_long_permission="DENY",
        mr_short_permission="ALLOW",
        trend_long_permission="DENY",
        trend_short_permission="DENY",
        btc_ret_24h=0.021,
        btc_ret_4h=-0.0004,
    )
    ok_s, why_s = check_open(side="SHORT", engine_source="MR", entry_mode="MR_EDGE")
    ok_l, why_l = check_open(side="LONG", engine_source="MR", entry_mode="MR_EDGE")
    assert ok_s is False, why_s
    assert "EXPLICIT_DIRECTIONAL_BAN" in why_s
    assert ok_l is False
    assert "IMPULSE_4H_REVERSAL" in why_l


def test_impulse_stall_does_not_remove_a_side_already_allowed(monkeypatch):
    """The stall closes the old side. A side the book already allowed stays open."""
    monkeypatch.setenv("V5_P0_DIRECTIONAL_GUARD", "1")
    monkeypatch.setattr(
        "engine.orthogonal.directional_guard.live_open_bias_side",
        lambda: "",
    )
    DirectionalGuardManager.get()._last = GuardSnapshot(
        guard_state=GUARD_OFF,
        blocked_side="SHORT",
        block_reason="IMPULSE_4H_REVERSAL(stalled=DOWN,24h=-0.0200,4h=0.0010)",
        mr_premise="VALID",
        mr_lean="NONE",
        mr_long_permission="ALLOW",
        mr_short_permission="DENY",
    )
    ok_l, why_l = check_open(side="LONG", engine_source="MR", entry_mode="MR_EDGE")
    ok_s, why_s = check_open(side="SHORT", engine_source="MR", entry_mode="MR_EDGE")
    assert ok_l is True, why_l
    assert "ENGINE_OWNS_SIDE" not in why_l
    assert ok_s is False
    assert "IMPULSE_4H_REVERSAL" in why_s


def test_stalled_impulse_blocks_follow_turn_continuation(monkeypatch):
    monkeypatch.setenv("V5_P0_DIRECTIONAL_GUARD", "1")
    monkeypatch.setattr(
        "engine.orthogonal.directional_guard.live_open_bias_side",
        lambda: "DOWN",
    )
    mgr = DirectionalGuardManager.get()
    mgr._last = GuardSnapshot(
        guard_state=GUARD_OFF,
        blocked_side="BOTH",
        block_reason="IMPULSE_4H_REVERSAL(stalled=DOWN,24h=-0.0240,4h=-0.0007)",
        mr_lean="DOWN",
        mr_long_permission="DENY",
        mr_short_permission="DENY",
        btc_ret_24h=-0.024,
        btc_ret_4h=-0.0007,
    )
    ok_s, why_s = check_open(side="SHORT", engine_source="MR", entry_mode="MR_EDGE")
    assert ok_s is False
    assert "IMPULSE_4H_REVERSAL" in why_s


def test_confirmed_trend_grants_only_the_aligned_trend_side(monkeypatch):
    from types import SimpleNamespace

    from engine.orthogonal import directional_guard as dg
    from engine.orthogonal.directional_guard import (
        DirectionalGuardManager,
        GuardEvidence,
        check_open,
    )

    def run(bias: str, engine: str, btc4: float, n_up: int, n_down: int, median: float):
        dec = SimpleNamespace(portfolio_engine=engine, directional_bias=bias)
        monkeypatch.setattr("engine.orthogonal.runtime.last_portfolio_decision", lambda: dec)
        DirectionalGuardManager.reset()
        ev = GuardEvidence(
            n_valid=24, n_up=n_up, n_down=n_down, n_neutral=24 - n_up - n_down,
            median_ret=median, fresh=True,
            btc_ret_4h=btc4, btc_ret_24h=btc4,
            btc_last=80000.0, chop_4h=True,
            h1_major="NONE", h1_small="NONE",
        )
        snap = None
        for _ in range(3):
            snap = DirectionalGuardManager.get().note_window(ev)
        return snap

    for bias, side, counter, btc4, up, down, med in (
        ("CLEAR_DOWN", "SHORT", "LONG", -0.012, 1, 23, -0.03),
        ("STRONG_UP", "LONG", "SHORT", 0.012, 23, 1, 0.03),
    ):
        snap = run(bias, "TREND", btc4, up, down, med)
        perm = snap.trend_short_permission if side == "SHORT" else snap.trend_long_permission
        other = snap.trend_long_permission if side == "SHORT" else snap.trend_short_permission
        assert perm == "ALLOW"
        assert other == "DENY"
        ok, _ = check_open(side=side, engine_source="TREND", entry_mode="TREND_CONTINUATION_TOPOLOGY")
        bad, _ = check_open(side=counter, engine_source="TREND", entry_mode="TREND_CONTINUATION_TOPOLOGY")
        assert ok is True
        assert bad is False

    # WEAK is MR, and a lean against the portfolio trend grants nothing.
    snap = run("WEAK_DOWN", "MR", -0.012, 1, 23, -0.03)
    assert snap.trend_short_permission == "DENY"
    snap = run("CLEAR_DOWN", "TREND", 0.012, 23, 1, 0.03)
    assert snap.trend_short_permission == "DENY"
    assert snap.trend_long_permission == "DENY"
    DirectionalGuardManager.reset()


def test_explicit_directional_ban_beats_counter_on_the_two_november_fills(monkeypatch):
    """SOL long on 2026-11-24 and OP short on 2026-11-22.

    Both filled because OK:P0_COUNTER_TREND ran before the DIRECTIONAL ban.
    With-direction opens and an OFF book with no directional ban stay open.
    This gate does not flatten a position that is already on.
    """
    monkeypatch.setenv("V5_P0_DIRECTIONAL_GUARD", "1")
    monkeypatch.setattr(
        "engine.orthogonal.directional_guard.live_open_bias_side",
        lambda: "",
    )
    mgr = DirectionalGuardManager.get()

    mgr._last = GuardSnapshot(
        market_direction="DOWN",
        guard_state=GUARD_DOWN,
        blocked_side="LONG",
        block_reason="DIRECTIONAL_DOWN_BLOCK_MR_LONG",
        mr_premise="WEAK",
        mr_lean="DOWN",
        mr_long_permission="DENY",
        mr_short_permission="ALLOW",
    )
    ok_sol, why_sol = check_open(side="LONG", engine_source="MR", entry_mode="MR_EDGE")
    assert ok_sol is False
    assert "EXPLICIT_DIRECTIONAL_BAN" in why_sol
    ok_with, why_with = check_open(side="SHORT", engine_source="MR", entry_mode="MR_EDGE")
    assert ok_with is True
    assert "EXPLICIT_DIRECTIONAL_BAN" not in why_with

    mgr._last = GuardSnapshot(
        market_direction="UP",
        guard_state=GUARD_UP,
        blocked_side="SHORT",
        block_reason="DIRECTIONAL_UP_BLOCK_MR_SHORT",
        mr_premise="WEAK",
        mr_lean="UP",
        mr_long_permission="ALLOW",
        mr_short_permission="DENY",
    )
    ok_op, why_op = check_open(side="SHORT", engine_source="MR", entry_mode="MR_EDGE")
    assert ok_op is False
    assert "EXPLICIT_DIRECTIONAL_BAN" in why_op
    ok_up_long, why_up_long = check_open(side="LONG", engine_source="MR", entry_mode="MR_EDGE")
    assert ok_up_long is True
    assert "EXPLICIT_DIRECTIONAL_BAN" not in why_up_long

    mgr._last = GuardSnapshot(
        market_direction="NONE",
        guard_state=GUARD_OFF,
        blocked_side="LONG",
        block_reason="MR_PREMISE_BROKEN(BOUNDARY_WALK_DOWN)",
        mr_premise="BROKEN",
        mr_lean="DOWN",
        mr_long_permission="DENY",
        mr_short_permission="ALLOW",
    )
    ok_off, why_off = check_open(side="LONG", engine_source="MR", entry_mode="MR_EDGE")
    assert ok_off is True
    assert why_off.startswith("OK:P0_COUNTER_TREND")
    assert check_open(side="SHORT", engine_source="MR", entry_mode="MR_EDGE")[0] is True
