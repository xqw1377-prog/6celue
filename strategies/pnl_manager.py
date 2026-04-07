"""
Strategy 6: Dual-Axis PnL Manager

Pressure-driven position sizing and tiered take-profit:
- Exponential position scaling based on Omega pressure
- Tier 1 (50% of expected move): reduce 30%, move SL to entry
- Tier 2 (100% of expected move): close all
- Dynamic stop-loss on Omega collapse

Config reference: config/strategies/pnl_manager_v1.yaml
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from core.logic_alignment import SignalResult, TradeSide
from core.physics_engine import PhysicsSnapshot
from core.truth import (
    ATR_MULTIPLIER,
    BASE_POSITION_SIZE,
    DEFAULT_LEVERAGE,
    EXPONENTIAL_FACTOR,
    MAX_POSITION_SIZE,
    OMEGA_COLLAPSE_THRESHOLD,
    OMEGA_COLLAPSE_WINDOW_MIN,
    OMEGA_VACUUM_THRESHOLD,
    SL_PERCENT,
    TIER1_PNL_PCT,
    TIER1_REDUCE_PCT,
    TIER2_PNL_PCT,
    TIER2_REDUCE_PCT,
)
from strategies.base import BaseStrategy, StrategyVerdict, Verdict


@dataclass
class TakeProfitTier:
    """A take-profit tier with target and action."""
    name: str
    pnl_percentage: float       # % of expected move
    reduce_position: float      # % to close
    stop_loss_action: str       # "move_to_entry" or "close_all"


@dataclass
class PnlPlan:
    """Complete PnL management plan for a trade."""
    position_size: float = 0.0
    leverage: int = DEFAULT_LEVERAGE
    entry_price: float = 0.0
    stop_loss: float = 0.0
    take_profit_tiers: list[TakeProfitTier] = field(default_factory=list)
    omega_collapse_exit: bool = True


DEFAULT_TIERS = [
    TakeProfitTier(
        name="Tier 1 (Break-even Zone)",
        pnl_percentage=TIER1_PNL_PCT,
        reduce_position=TIER1_REDUCE_PCT,
        stop_loss_action="move_to_entry",
    ),
    TakeProfitTier(
        name="Tier 2 (Terminal Zone)",
        pnl_percentage=TIER2_PNL_PCT,
        reduce_position=TIER2_REDUCE_PCT,
        stop_loss_action="close_all",
    ),
]


class PnlManagerStrategy(BaseStrategy):
    """
    Dual-axis PnL management strategy.

    Axis 1: Pressure-driven position sizing (exponential scaling with Omega)
    Axis 2: God-view tiered take-profit with dynamic stop-loss
    """

    def __init__(
        self,
        tiers: list[TakeProfitTier] | None = None,
        leverage: int = DEFAULT_LEVERAGE,
    ) -> None:
        self._tiers = tiers or DEFAULT_TIERS
        self._leverage = leverage
        # Track recent omega for collapse detection per symbol
        self._omega_history: dict[str, list[float]] = {}

    @property
    def name(self) -> str:
        return "pnl_manager"

    def record_omega(self, symbol: str, omega: float) -> None:
        """Track omega for collapse detection."""
        sym = symbol.upper()
        if sym not in self._omega_history:
            self._omega_history[sym] = []
        self._omega_history[sym].append(omega)
        # Keep last ~20 readings
        if len(self._omega_history[sym]) > 20:
            self._omega_history[sym] = self._omega_history[sym][-20:]

    def evaluate(
        self,
        signal: SignalResult,
        snapshot: PhysicsSnapshot,
        symbol: str,
        context: dict[str, Any] | None = None,
    ) -> StrategyVerdict:
        sym = symbol.upper()
        self.record_omega(sym, snapshot.omega)

        # --- Axis 1: Position sizing ---
        position_size = self._compute_position_size(snapshot.omega)
        position_multiplier = position_size / BASE_POSITION_SIZE if BASE_POSITION_SIZE > 0 else 1.0

        # --- Axis 2: Dynamic stop-loss (Omega collapse) ---
        if self._detect_omega_collapse(sym):
            return StrategyVerdict(
                strategy_name=self.name,
                verdict=Verdict.REJECT,
                reason="Omega collapse detected: emergency exit recommended",
                adjustments={
                    "action": "EMERGENCY_EXIT",
                    "omega_history": self._omega_history.get(sym, [])[-5:],
                },
            )

        # --- ATR-based stop-loss adjustment (compute first so TP targets align) ---
        adjusted_sl = self._compute_atr_stop(signal, snapshot)

        # --- Compute take-profit targets using the ATR-adjusted SL ---
        tp_targets = self._compute_take_profit_targets(signal, snapshot, adjusted_sl)

        return StrategyVerdict(
            strategy_name=self.name,
            verdict=Verdict.ENHANCE,
            reason=f"PnL plan: size={position_size:.4f}, tiers={len(self._tiers)}",
            position_multiplier=position_multiplier,
            adjusted_stop_loss=adjusted_sl,
            take_profit_targets=tp_targets,
            adjustments={
                "position_size": position_size,
                "leverage": self._leverage,
                "tiers": [
                    {"name": t.name, "pnl_pct": t.pnl_percentage, "reduce": t.reduce_position}
                    for t in self._tiers
                ],
            },
        )

    def _compute_position_size(self, omega: float) -> float:
        """Exponential position scaling based on Omega pressure."""
        if omega < OMEGA_VACUUM_THRESHOLD:
            return BASE_POSITION_SIZE * 0.5

        # Exponential scaling: size = base * (omega / threshold) ^ factor
        ratio = omega / OMEGA_VACUUM_THRESHOLD
        size = BASE_POSITION_SIZE * (ratio ** EXPONENTIAL_FACTOR)
        return min(size, MAX_POSITION_SIZE)

    def _compute_take_profit_targets(
        self, signal: SignalResult, snapshot: PhysicsSnapshot,
        adjusted_sl: float | None = None,
    ) -> list[float]:
        """Compute price targets for each take-profit tier."""
        sl = adjusted_sl if adjusted_sl is not None else signal.stop_loss
        if sl == 0 or signal.entry_price == 0:
            return []

        risk_distance = abs(signal.entry_price - sl)
        targets: list[float] = []

        for tier in self._tiers:
            # Use risk:reward based on tier percentage
            reward = risk_distance * 2.0 * tier.pnl_percentage
            if signal.side == TradeSide.LONG:
                target = signal.entry_price + reward
            elif signal.side == TradeSide.SHORT:
                target = signal.entry_price - reward
            else:
                continue
            targets.append(target)

        return targets

    def _compute_atr_stop(
        self, signal: SignalResult, snapshot: PhysicsSnapshot
    ) -> float:
        """Compute ATR-based stop-loss."""
        if snapshot.atr_14 <= 0 or signal.entry_price <= 0:
            return signal.stop_loss

        atr_distance = snapshot.atr_14 * ATR_MULTIPLIER

        if signal.side == TradeSide.LONG:
            atr_sl = signal.entry_price - atr_distance
        elif signal.side == TradeSide.SHORT:
            atr_sl = signal.entry_price + atr_distance
        else:
            return signal.stop_loss

        # Use the tighter stop (closer to entry) between ATR and 4H-based
        if signal.side == TradeSide.LONG:
            return max(atr_sl, signal.stop_loss) if signal.stop_loss > 0 else atr_sl
        else:
            return min(atr_sl, signal.stop_loss) if signal.stop_loss > 0 else atr_sl

    def _detect_omega_collapse(self, symbol: str) -> bool:
        """Detect sudden Omega collapse (pressure disintegration)."""
        history = self._omega_history.get(symbol, [])
        if len(history) < 3:
            return False

        recent = history[-OMEGA_COLLAPSE_WINDOW_MIN:]
        if len(recent) < 2:
            return False

        # Check if omega dropped from above threshold to below collapse level
        peak = max(recent[:-1])
        current = recent[-1]

        return (
            peak >= OMEGA_VACUUM_THRESHOLD
            and current <= OMEGA_COLLAPSE_THRESHOLD
        )

    def reset(self) -> None:
        self._omega_history.clear()
