"""Trade State Machine - Controls DESE/Trailing behavior based on trade progress.

States:
  EARLY       (pnl_R < 1.0): DESE active, trailing OFF
  TRENDING    (pnl_R < 2.0): DESE relaxed (×1.2), trailing LIGHT
  PROTECTED   (pnl_R >= 2.0): DESE disabled, trailing AGGRESSIVE
"""
from __future__ import annotations

from enum import Enum
from typing import Any


class TradeState(Enum):
    EARLY = "EARLY"
    TRENDING = "TRENDING"
    PROTECTED = "PROTECTED"


class StateMachine:
    """Deterministic state machine for a single trade."""

    def __init__(
        self,
        state1_threshold: float = 1.0,
        state2_threshold: float = 2.0,
    ):
        self.state1_threshold = state1_threshold
        self.state2_threshold = state2_threshold

    def get_state(self, best_r: float) -> TradeState:
        """Determine current trade state from best R-multiple achieved."""
        if best_r >= self.state2_threshold:
            return TradeState.PROTECTED
        if best_r >= self.state1_threshold:
            return TradeState.TRENDING
        return TradeState.EARLY

    def get_dese_multiplier(self, state: TradeState) -> float:
        """Return DESE threshold multiplier for this state."""
        if state == TradeState.PROTECTED:
            return 0.0  # disabled
        if state == TradeState.TRENDING:
            return 1.2  # relaxed
        return 1.0  # EARLY: full sensitivity

    def is_trailing_active(self, state: TradeState) -> bool:
        """Whether trailing stop should be active."""
        return state in (TradeState.TRENDING, TradeState.PROTECTED)

    def get_trailing_intensity(self, state: TradeState) -> str:
        """Return trailing intensity level."""
        if state == TradeState.PROTECTED:
            return "AGGRESSIVE"
        if state == TradeState.TRENDING:
            return "LIGHT"
        return "OFF"
