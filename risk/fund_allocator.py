"""
Fund Allocator: manages capital distribution across 12 trading agents.

Supports three allocation modes:
- equal: Each symbol gets 1/N of total capital
- weighted: Custom weights per symbol (must sum to 1.0)
- dynamic: Weights adjusted by recent win-rate and Omega strength

The allocator prevents over-exposure by capping each symbol's max
notional position based on its allocated capital × leverage.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from typing import Any

from core.truth import DEFAULT_LEVERAGE

logger = logging.getLogger(__name__)

# Default weights when using "weighted" mode (sums to 1.0)
# Based on V5 backtest ranking: higher annual return -> higher weight
DEFAULT_WEIGHTS: dict[str, float] = {
    "AAVEUSDT": 0.12,
    "ADAUSDT": 0.11,
    "LINKUSDT": 0.10,
    "TAOUSDT": 0.10,
    "LTCUSDT": 0.09,
    "DOTUSDT": 0.09,
    "DOGEUSDT": 0.08,
    "XRPUSDT": 0.08,
    "BNBUSDT": 0.07,
    "SOLUSDT": 0.06,
    "ETHUSDT": 0.05,
    "BTCUSDT": 0.05,
}


@dataclass
class SymbolAllocation:
    """Allocation result for a single symbol."""
    symbol: str = ""
    weight: float = 0.0
    allocated_usd: float = 0.0
    used_usd: float = 0.0
    available_usd: float = 0.0
    max_position_usd: float = 0.0


@dataclass
class AllocationConfig:
    """Configuration for the fund allocator."""
    mode: str = "equal"  # "equal", "weighted", "dynamic"
    custom_weights: dict[str, float] = field(default_factory=dict)
    leverage: int = DEFAULT_LEVERAGE
    reserve_pct: float = 0.05  # Keep 5% as reserve (not allocated)


class FundAllocator:
    """
    Distributes total capital across symbols based on allocation mode.

    Usage:
        allocator = FundAllocator(config, symbols)
        allocations = allocator.compute(total_balance, used_margins)
        available = allocator.get_available(symbol, total_balance, used_margins)
    """

    def __init__(
        self,
        config: AllocationConfig,
        symbols: list[str],
    ) -> None:
        self._config = config
        self._symbols = symbols
        self._dynamic_scores: dict[str, float] = {}

    @property
    def mode(self) -> str:
        return self._config.mode

    def set_mode(self, mode: str) -> None:
        if mode not in ("equal", "weighted", "dynamic"):
            raise ValueError(f"Invalid allocation mode: {mode}")
        self._config.mode = mode

    def set_custom_weights(self, weights: dict[str, float]) -> None:
        """Set custom weights for weighted mode. Must sum to ~1.0."""
        total = sum(weights.values())
        if abs(total - 1.0) > 0.01:
            raise ValueError(f"Weights must sum to 1.0, got {total:.4f}")
        self._config.custom_weights = dict(weights)

    def update_dynamic_scores(
        self,
        win_rates: dict[str, float],
        omega_means: dict[str, float],
    ) -> None:
        """
        Update dynamic scores from recent performance.

        score = 0.6 * normalized_win_rate + 0.4 * normalized_omega
        """
        all_syms = self._symbols
        if not all_syms:
            return

        # Normalize win rates (0-1 range already)
        wr_values = [win_rates.get(s, 0.5) for s in all_syms]
        wr_sum = sum(wr_values) or 1.0

        # Normalize omega means
        om_values = [omega_means.get(s, 1.0) for s in all_syms]
        om_sum = sum(om_values) or 1.0

        for i, sym in enumerate(all_syms):
            wr_norm = wr_values[i] / wr_sum
            om_norm = om_values[i] / om_sum
            self._dynamic_scores[sym] = 0.6 * wr_norm + 0.4 * om_norm

    def _compute_weights(self) -> dict[str, float]:
        """Compute weights based on current mode."""
        n = len(self._symbols)
        if n == 0:
            return {}

        if self._config.mode == "equal":
            w = 1.0 / n
            return {s: w for s in self._symbols}

        if self._config.mode == "weighted":
            weights = {}
            for s in self._symbols:
                weights[s] = self._config.custom_weights.get(
                    s, DEFAULT_WEIGHTS.get(s, 1.0 / n)
                )
            # Normalize
            total = sum(weights.values()) or 1.0
            return {s: w / total for s, w in weights.items()}

        if self._config.mode == "dynamic":
            if not self._dynamic_scores:
                # Fallback to equal if no scores yet
                w = 1.0 / n
                return {s: w for s in self._symbols}
            total = sum(self._dynamic_scores.get(s, 1.0 / n) for s in self._symbols)
            if total <= 0:
                total = 1.0
            return {
                s: self._dynamic_scores.get(s, 1.0 / n) / total
                for s in self._symbols
            }

        # Fallback
        w = 1.0 / n
        return {s: w for s in self._symbols}

    def compute(
        self,
        total_balance: float,
        used_margins: dict[str, float] | None = None,
    ) -> dict[str, SymbolAllocation]:
        """
        Compute allocations for all symbols.

        Args:
            total_balance: Total USDT wallet balance
            used_margins: {symbol: margin_usd} currently locked per symbol
        """
        if used_margins is None:
            used_margins = {}

        reserve = total_balance * self._config.reserve_pct
        allocatable = total_balance - reserve
        if allocatable <= 0:
            allocatable = 0

        weights = self._compute_weights()
        result: dict[str, SymbolAllocation] = {}

        for sym in self._symbols:
            w = weights.get(sym, 0.0)
            allocated = allocatable * w
            used = used_margins.get(sym, 0.0)
            available = max(0.0, allocated - used)
            max_pos = allocated * self._config.leverage

            result[sym] = SymbolAllocation(
                symbol=sym,
                weight=w,
                allocated_usd=allocated,
                used_usd=used,
                available_usd=available,
                max_position_usd=max_pos,
            )

            logger.debug(
                "[FundAllocator] %s: weight=%.2f%% alloc=$%.2f used=$%.2f avail=$%.2f max=$%.2f",
                sym, w * 100, allocated, used, available, max_pos,
            )

        return result

    def get_available(
        self,
        symbol: str,
        total_balance: float,
        used_margins: dict[str, float] | None = None,
    ) -> float:
        """Get available balance for a specific symbol."""
        allocations = self.compute(total_balance, used_margins)
        alloc = allocations.get(symbol)
        if alloc is None:
            return 0.0
        return alloc.available_usd
