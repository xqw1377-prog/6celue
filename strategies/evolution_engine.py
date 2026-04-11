"""
Strategy 5: Evolutionary Autophagy Engine

Self-healing strategy that monitors for rule drift:
- Compares real-time win-rate against historical baseline
- Downweights failing factors automatically
- Triggers logic version evolution when stability threshold reached

Config reference: config/strategies/evolution_engine.yaml
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from core.logic_alignment import SignalResult
from core.physics_engine import PhysicsSnapshot
from core.truth import (
    CERTAINTY_PREMIUM_RESERVE,
    EVOLUTION_DECAY_THRESHOLD,
    EVOLUTION_DOWNWEIGHT_FACTOR,
    EVOLUTION_SCORE_FULL,
    EVOLUTION_STABILITY_ALPHA,
    OMEGA_VACUUM_THRESHOLD,
)
from strategies.base import BaseStrategy, StrategyVerdict, Verdict


@dataclass
class EvolutionState:
    """Tracks evolution engine state per symbol."""
    historical_win_rate: float = 0.75
    realtime_win_rate: float = 0.75
    total_trades: int = 0
    winning_trades: int = 0
    logic_version: str = "V1.0"
    stability_alpha: float = 0.0
    factor_downweights: dict[str, float] = field(default_factory=dict)
    last_evolution_ts: float = 0.0


class EvolutionEngineStrategy(BaseStrategy):
    """
    Evolutionary autophagy: monitors win-rate drift and self-heals.

    - When delta(win_rate) < -threshold: factors are downweighted
    - When stability_alpha > threshold: logic version evolves
    - Certainty premium: dream reserve for very high-confidence signals
    """

    def __init__(self) -> None:
        self._states: dict[str, EvolutionState] = {}

    @property
    def name(self) -> str:
        return "evolution_engine"

    def get_state(self, symbol: str) -> EvolutionState:
        sym = symbol.upper()
        if sym not in self._states:
            self._states[sym] = EvolutionState()
        return self._states[sym]

    def record_outcome(self, symbol: str, is_win: bool) -> None:
        """Record a trade outcome for evolution tracking."""
        state = self.get_state(symbol)
        state.total_trades += 1
        if is_win:
            state.winning_trades += 1
        if state.total_trades > 0:
            state.realtime_win_rate = state.winning_trades / state.total_trades

        # Update stability_alpha: EMA of (1 - |drift|).
        # Measures how closely real-time performance tracks the historical
        # baseline.  When the strategy performs consistently near its
        # baseline over many trades, alpha climbs toward 1.0 and
        # eventually triggers logic-version evolution.
        drift = state.realtime_win_rate - state.historical_win_rate
        consistency = max(0.0, 1.0 - abs(drift) / EVOLUTION_DECAY_THRESHOLD)
        ema_weight = 0.15  # smoothing factor — higher = faster adaptation
        state.stability_alpha = (
            state.stability_alpha * (1 - ema_weight) + consistency * ema_weight
        )

        # Check for decay
        if drift < -EVOLUTION_DECAY_THRESHOLD:
            self._apply_decay(state)

        # Check for evolution
        if state.stability_alpha >= EVOLUTION_STABILITY_ALPHA:
            self._evolve(state)
            # Reset alpha after evolution so the next version must re-earn it
            state.stability_alpha = 0.0

    def set_historical_baseline(self, symbol: str, win_rate: float) -> None:
        """Set the historical win-rate baseline for drift detection."""
        state = self.get_state(symbol)
        state.historical_win_rate = win_rate
        # Also initialize realtime_win_rate to baseline when no trades yet,
        # so drift starts at zero instead of a phantom +0.30
        if state.total_trades == 0:
            state.realtime_win_rate = win_rate

    def evaluate(
        self,
        signal: SignalResult,
        snapshot: PhysicsSnapshot,
        symbol: str,
        context: dict[str, Any] | None = None,
    ) -> StrategyVerdict:
        state = self.get_state(symbol)

        # Compute drift
        delta = state.realtime_win_rate - state.historical_win_rate

        # Need minimum trades before drift-based decisions are meaningful.
        # With < 10 trades, a single loss can swing win-rate wildly.
        MIN_TRADES_FOR_DRIFT = 10

        # Severe drift: reject signals
        if state.total_trades >= MIN_TRADES_FOR_DRIFT and delta < -EVOLUTION_DECAY_THRESHOLD * 2:
            return StrategyVerdict(
                strategy_name=self.name,
                verdict=Verdict.REJECT,
                reason=(
                    f"Severe drift: realtime={state.realtime_win_rate:.2%} vs "
                    f"historical={state.historical_win_rate:.2%}, delta={delta:.2%}"
                ),
                adjustments={
                    "delta_win_rate": delta,
                    "logic_version": state.logic_version,
                },
            )

        # Moderate drift: reduce position
        if state.total_trades >= MIN_TRADES_FOR_DRIFT and delta < -EVOLUTION_DECAY_THRESHOLD:
            multiplier = max(0.3, 1.0 + delta)
            return StrategyVerdict(
                strategy_name=self.name,
                verdict=Verdict.PASS,
                reason=f"Moderate drift: delta={delta:.2%}, position reduced",
                position_multiplier=multiplier,
                adjustments={
                    "delta_win_rate": delta,
                    "factor_downweights": state.factor_downweights,
                },
            )

        # Certainty premium: if Omega is very high and stability is good
        omega_premium = snapshot.omega / OMEGA_VACUUM_THRESHOLD if OMEGA_VACUUM_THRESHOLD > 0 else 0
        evolution_score = min(1.0, state.stability_alpha / EVOLUTION_STABILITY_ALPHA)

        if omega_premium > 1.25 and evolution_score > EVOLUTION_SCORE_FULL * 0.8:
            # Dream reserve: enhance position
            return StrategyVerdict(
                strategy_name=self.name,
                verdict=Verdict.ENHANCE,
                reason=f"Certainty premium: omega={omega_premium:.2f}x, evolution={evolution_score:.3f}",
                position_multiplier=1.0 + CERTAINTY_PREMIUM_RESERVE,
                adjustments={
                    "evolution_score": evolution_score,
                    "logic_version": state.logic_version,
                },
            )

        return StrategyVerdict(
            strategy_name=self.name,
            verdict=Verdict.PASS,
            reason=f"Evolution OK: delta={delta:.2%}, version={state.logic_version}",
            adjustments={
                "delta_win_rate": delta,
                "logic_version": state.logic_version,
                "total_trades": state.total_trades,
            },
        )

    def _apply_decay(self, state: EvolutionState) -> None:
        """Downweight failing factors."""
        for key in ["delta_oi", "funding"]:
            current = state.factor_downweights.get(key, 1.0)
            state.factor_downweights[key] = current * EVOLUTION_DOWNWEIGHT_FACTOR

    def _evolve(self, state: EvolutionState) -> None:
        """Trigger logic version evolution."""
        parts = state.logic_version.split(".")
        try:
            minor = int(parts[-1]) + 1
            state.logic_version = f"{parts[0]}.{minor}"
        except (ValueError, IndexError):
            state.logic_version = "V2.0"
        state.last_evolution_ts = time.time()
        # Reset downweights after evolution
        state.factor_downweights.clear()

    def reset(self) -> None:
        self._states.clear()
