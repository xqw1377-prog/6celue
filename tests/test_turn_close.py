"""Adverse lots close only after the portfolio bias has held."""
from engine.orthogonal.turn_close import TurnCloseClock, bias_held, position_action


def test_bias_must_hold_before_arming():
    clock = TurnCloseClock()
    assert bias_held(clock, "UP", 1_000.0, 1800) is False
    assert bias_held(clock, "UP", 1_000.0 + 1799, 1800) is False
    assert bias_held(clock, "NONE", 3_000.0, 1800) is False
    assert bias_held(clock, "UP", 4_000.0, 1800) is False
    assert bias_held(clock, "UP", 4_000.0 + 1800, 1800) is True


def test_underwater_adverse_closes_profitable_waits():
    action, be = position_action(
        armed=True, bias_side="UP", pos_side="SHORT",
        current_r=-0.2, be_since=0.0, now=10_000.0, hold_s=1800,
    )
    assert action == "full_close"
    action, be = position_action(
        armed=True, bias_side="UP", pos_side="SHORT",
        current_r=0.4, be_since=0.0, now=10_000.0, hold_s=1800,
    )
    assert action == "tighten_be"
    assert be == 10_000.0
    action, be = position_action(
        armed=True, bias_side="UP", pos_side="SHORT",
        current_r=0.4, be_since=10_000.0, now=11_000.0, hold_s=1800,
    )
    assert action == "none"
    action, _ = position_action(
        armed=True, bias_side="UP", pos_side="SHORT",
        current_r=0.4, be_since=10_000.0, now=11_800.0, hold_s=1800,
    )
    assert action == "full_close"


def test_with_trend_and_unarmed_do_nothing():
    action, be = position_action(
        armed=True, bias_side="UP", pos_side="LONG",
        current_r=-1.0, be_since=5.0, now=9_000.0, hold_s=1800,
    )
    assert action == "none"
    assert be == 0.0
    action, _ = position_action(
        armed=False, bias_side="UP", pos_side="SHORT",
        current_r=-1.0, be_since=0.0, now=9_000.0, hold_s=1800,
    )
    assert action == "none"
