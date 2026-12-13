"""Reproduced direction conflict. The contract fix is not applied in this commit.

Current OPEN_FOLLOWS_TURN runs before the explicit directional ban, so an
ordinary portfolio bias can allow the side the guard has banned. The proposed
contract is: a DIRECTIONAL_UP / DIRECTIONAL_DOWN ban is checked first and
cannot be skipped by live bias. A stall reason does not by itself grant the
opposite side. Unknown data blocks new opens and does not flatten.
"""
from __future__ import annotations

import pytest

from engine.orthogonal.directional_guard import (
    GUARD_DOWN,
    GUARD_OFF,
    GUARD_STALE,
    GUARD_UP,
    DirectionalGuardManager,
    GuardSnapshot,
    check_open,
)


def _snap(**kw) -> None:
    DirectionalGuardManager.get()._last = GuardSnapshot(**kw)


def _open(side: str) -> tuple[bool, str]:
    return check_open(side=side, engine_source="MR", entry_mode="MR_EDGE")


@pytest.fixture(autouse=True)
def _guard(monkeypatch):
    monkeypatch.setenv("V5_P0_DIRECTIONAL_GUARD", "1")
    DirectionalGuardManager.reset()
    yield
    DirectionalGuardManager.reset()


def test_opposite_bias_currently_overrides_an_explicit_ban(monkeypatch):
    monkeypatch.setattr(
        "engine.orthogonal.directional_guard.live_open_bias_side",
        lambda: "UP",
    )
    _snap(
        market_direction="DOWN",
        guard_state=GUARD_DOWN,
        blocked_side="LONG",
        block_reason="DIRECTIONAL_DOWN_BLOCK_MR_LONG",
        mr_premise="VALID",
        mr_lean="DOWN",
        mr_long_permission="DENY",
        mr_short_permission="ALLOW",
    )
    ok_long, why_long = _open("LONG")
    ok_short, why_short = _open("SHORT")
    # Reproduced defect: the banned long is allowed because bias is UP.
    assert ok_long is True
    assert "OPEN_FOLLOWS_TURN" in why_long
    assert ok_short is False

    monkeypatch.setattr(
        "engine.orthogonal.directional_guard.live_open_bias_side",
        lambda: "DOWN",
    )
    _snap(
        market_direction="UP",
        guard_state=GUARD_UP,
        blocked_side="SHORT",
        block_reason="DIRECTIONAL_UP_BLOCK_MR_SHORT",
        mr_premise="VALID",
        mr_lean="UP",
        mr_long_permission="ALLOW",
        mr_short_permission="DENY",
    )
    ok_short, why_short = _open("SHORT")
    ok_long, why_long = _open("LONG")
    assert ok_short is True
    assert "OPEN_FOLLOWS_TURN" in why_short
    assert ok_long is False


def test_matching_bias_still_hits_the_explicit_ban(monkeypatch):
    monkeypatch.setattr(
        "engine.orthogonal.directional_guard.live_open_bias_side",
        lambda: "DOWN",
    )
    _snap(
        guard_state=GUARD_DOWN,
        blocked_side="LONG",
        block_reason="DIRECTIONAL_DOWN_BLOCK_MR_LONG",
        mr_lean="DOWN",
        mr_long_permission="DENY",
        mr_short_permission="ALLOW",
    )
    ok_long, why_long = _open("LONG")
    ok_short, why_short = _open("SHORT")
    assert ok_long is False and "EXPLICIT_DIRECTIONAL_BAN" in why_long
    assert ok_short is True and "OPEN_FOLLOWS_TURN" in why_short


def test_unknown_guard_blocks_both_new_sides(monkeypatch):
    monkeypatch.setattr(
        "engine.orthogonal.directional_guard.live_open_bias_side",
        lambda: "UP",
    )
    _snap(guard_state=GUARD_STALE, blocked_side="BOTH", block_reason="STALE")
    assert _open("LONG")[0] is False
    assert _open("SHORT")[0] is False


def test_stall_does_not_use_the_impulse_grant_for_the_new_side(monkeypatch):
    """The engine grant stays closed. Counter-lean can still allow the reverse.

    That second allowance is the contract gap: a stall is not a new-direction
    confirmation. This test records the current split and does not change it.
    """
    monkeypatch.setattr(
        "engine.orthogonal.directional_guard.live_open_bias_side",
        lambda: "UP",
    )
    _snap(
        guard_state=GUARD_OFF,
        blocked_side="SHORT",
        block_reason="IMPULSE_4H_REVERSAL(stalled=DOWN)",
        mr_premise="BROKEN",
        mr_lean="DOWN",
        mr_long_permission="ALLOW",
        mr_short_permission="DENY",
    )
    ok_long, why_long = _open("LONG")
    ok_short, why_short = _open("SHORT")
    assert "ENGINE_OWNS_SIDE" not in why_long
    assert "OPEN_FOLLOWS_TURN" not in why_long
    assert ok_short is False
    assert ok_long is True
    assert "P0_COUNTER_TREND" in why_long
