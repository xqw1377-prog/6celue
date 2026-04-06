"""
Base strategy interface for all 6 strategies.

Each strategy implements `evaluate()` which returns a StrategyVerdict:
- PASS: signal is allowed through this strategy's filter
- REJECT: signal is blocked by this strategy
- ENHANCE: signal is enhanced (e.g., position size boost)
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from enum import Enum
from typing import Any

from core.logic_alignment import SignalResult
from core.physics_engine import PhysicsSnapshot


class Verdict(str, Enum):
    PASS = "PASS"
    REJECT = "REJECT"
    ENHANCE = "ENHANCE"


@dataclass
class StrategyVerdict:
    """Result from a single strategy evaluation."""
    strategy_name: str = ""
    verdict: Verdict = Verdict.PASS
    reason: str = ""
    adjustments: dict[str, Any] = field(default_factory=dict)
    # Optional position multiplier (1.0 = no change)
    position_multiplier: float = 1.0
    # Optional modified stop-loss
    adjusted_stop_loss: float | None = None
    # Optional take-profit targets
    take_profit_targets: list[float] = field(default_factory=list)


class BaseStrategy(ABC):
    """Abstract base class for all trading strategies."""

    @property
    @abstractmethod
    def name(self) -> str:
        """Strategy identifier."""

    @abstractmethod
    def evaluate(
        self,
        signal: SignalResult,
        snapshot: PhysicsSnapshot,
        symbol: str,
        context: dict[str, Any] | None = None,
    ) -> StrategyVerdict:
        """
        Evaluate whether a signal passes this strategy's criteria.

        Args:
            signal: The computed signal from logic_alignment
            snapshot: Current physics state
            symbol: Trading pair (e.g., "BTCUSDT")
            context: Additional context (historical data, state, etc.)

        Returns:
            StrategyVerdict with PASS/REJECT/ENHANCE and adjustments
        """

    def reset(self) -> None:
        """Reset any internal state. Override if strategy is stateful."""
