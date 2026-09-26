"""portfolio_mode 与 capacity_state 分离状态机."""

from __future__ import annotations

from engine.position_continuity.portfolio_mode_fsm import (
    HardReleaseSignals,
    PortfolioModeSnapshot,
    TrendTickInput,
    may_fill_empty_slot,
    min_same_dir_for_lock,
    rotation_blocked_for_symbol,
    step_portfolio_mode,
)
from engine.position_continuity.trend_lifecycle import (
    PHASE_EXPANSION,
    PHASE_FRESH,
    PORTFOLIO_BUILD,
    PORTFOLIO_HOLD_LOCKED,
    PORTFOLIO_RELEASE,
)


def _tick(valid: bool = True, phase: str = PHASE_FRESH) -> TrendTickInput:
    return TrendTickInput(
        trend_permitted=True,
        trend_direction="LONG",
        phase=phase,
        regime="TREND_UP",
        data_quality="FRESH",
        trend_valid=valid,
    )


def test_locked_at_three_of_four_without_fourth():
    snap = PortfolioModeSnapshot(portfolio_mode=PORTFOLIO_BUILD, capacity_max=4)
    symbols = ["ETHUSDT", "SOLUSDT", "XMRUSDT"]
    for _ in range(min_same_dir_for_lock()):
        snap = step_portfolio_mode(snap, tick=_tick(), same_dir_symbols=symbols)
    assert snap.portfolio_mode == PORTFOLIO_HOLD_LOCKED
    assert snap.capacity_state == "3/4"
    assert may_fill_empty_slot(snap) is True


def test_lock_path_a_two_positions_two_checkpoints():
    snap = PortfolioModeSnapshot(portfolio_mode=PORTFOLIO_BUILD, capacity_max=4)
    syms = ["AUSDT", "BUSDT"]
    snap = step_portfolio_mode(snap, tick=_tick(), same_dir_symbols=syms)
    assert snap.portfolio_mode == PORTFOLIO_BUILD
    snap = step_portfolio_mode(snap, tick=_tick(), same_dir_symbols=syms)
    assert snap.portfolio_mode == PORTFOLIO_HOLD_LOCKED
    assert snap.capacity_state == "2/4"


def test_frozen_symbol_blocks_rotation_not_new_slot():
    snap = PortfolioModeSnapshot(
        portfolio_mode=PORTFOLIO_HOLD_LOCKED,
        capacity_same_dir=3,
        capacity_max=4,
        frozen_symbols=frozenset({"ETHUSDT", "SOLUSDT", "XMRUSDT"}),
    )
    blocked, why = rotation_blocked_for_symbol("ETHUSDT", snap)
    assert blocked is True
    assert "FrozenSymbolNoRotation" in why
    assert may_fill_empty_slot(snap) is True


def test_hard_btc_reversal_immediate_release():
    snap = PortfolioModeSnapshot(
        portfolio_mode=PORTFOLIO_HOLD_LOCKED,
        capacity_same_dir=4,
        capacity_max=4,
        frozen_symbols=frozenset({"A", "B", "C", "D"}),
        trend_valid_streak=5,
    )
    out = step_portfolio_mode(
        snap,
        tick=_tick(valid=False),
        hard=HardReleaseSignals(btc_reversal_confirmed=True),
        same_dir_symbols=["A", "B", "C", "D"],
    )
    assert out.portfolio_mode == PORTFOLIO_RELEASE
    assert out.frozen_symbols == frozenset()
    assert out.release_cause == "btc_reversal"


def test_release_requires_streak_not_single_bad_tick():
    snap = PortfolioModeSnapshot(portfolio_mode=PORTFOLIO_HOLD_LOCKED, capacity_max=4)
    syms = ["ETHUSDT"]
    out = step_portfolio_mode(snap, tick=_tick(valid=False), same_dir_symbols=syms)
    assert out.portfolio_mode == PORTFOLIO_HOLD_LOCKED
    out = step_portfolio_mode(out, tick=_tick(valid=False), same_dir_symbols=syms)
    assert out.portfolio_mode == PORTFOLIO_RELEASE


def test_build_not_entered_on_transition_regime():
    snap = PortfolioModeSnapshot()
    tick = TrendTickInput(
        trend_permitted=True,
        phase=PHASE_FRESH,
        regime="TRANSITION",
        data_quality="FRESH",
        trend_valid=True,
    )
    out = step_portfolio_mode(snap, tick=tick, same_dir_symbols=[])
    assert out.portfolio_mode != PORTFOLIO_BUILD


def test_one_slot_still_build_while_single_symbol():
    snap = PortfolioModeSnapshot(portfolio_mode=PORTFOLIO_BUILD, capacity_max=4)
    out = step_portfolio_mode(snap, tick=_tick(), same_dir_symbols=["ONLYUSDT"])
    assert out.portfolio_mode == PORTFOLIO_BUILD
    assert out.capacity_state == "1/4"
