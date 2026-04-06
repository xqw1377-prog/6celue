"""
Position Sizer: computes trade quantity based on account balance,
risk parameters, and strategy verdicts.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass

from core.truth import BASE_POSITION_SIZE, DEFAULT_LEVERAGE, MAX_POSITION_SIZE

logger = logging.getLogger(__name__)


@dataclass
class PositionParams:
    """Parameters for position sizing."""
    symbol: str = ""
    side: str = ""
    entry_price: float = 0.0
    stop_loss: float = 0.0
    available_balance: float = 0.0
    leverage: int = DEFAULT_LEVERAGE
    risk_per_trade_pct: float = 0.015  # 1.5% risk per trade
    max_trade_pct: float = 0.25        # Max single trade = 25% of allocated capital
    position_multiplier: float = 1.0   # From strategy verdicts


@dataclass
class PositionResult:
    """Computed position sizing result."""
    quantity: float = 0.0
    notional_usd: float = 0.0
    risk_usd: float = 0.0
    leverage: int = DEFAULT_LEVERAGE
    margin_required: float = 0.0


def compute_position(params: PositionParams) -> PositionResult:
    """
    Compute position quantity based on risk parameters.

    Uses fixed-fractional risk model:
    risk_usd = balance * risk_pct * multiplier
    quantity = risk_usd / |entry - stop_loss|
    """
    if params.entry_price <= 0 or params.available_balance <= 0:
        return PositionResult(leverage=params.leverage)

    # Risk amount in USD
    risk_usd = params.available_balance * params.risk_per_trade_pct * params.position_multiplier

    # Distance to stop-loss
    if params.stop_loss > 0:
        sl_distance = abs(params.entry_price - params.stop_loss)
    else:
        # Default: 0.3% of entry price
        sl_distance = params.entry_price * 0.003

    if sl_distance <= 0:
        return PositionResult(leverage=params.leverage)

    # Quantity based on risk
    quantity = risk_usd / sl_distance

    # Notional value
    notional = quantity * params.entry_price

    # Cap 1: single trade cannot exceed max_trade_pct of allocated capital
    max_trade_notional = params.available_balance * params.max_trade_pct * params.leverage
    if notional > max_trade_notional:
        quantity = max_trade_notional / params.entry_price
        notional = max_trade_notional
        logger.info(
            "[PositionSizer] %s capped by max_trade_pct (%.0f%% of allocation)",
            params.symbol, params.max_trade_pct * 100,
        )

    # Cap 2: absolute max position size (as fraction of balance * leverage)
    max_notional = params.available_balance * params.leverage * MAX_POSITION_SIZE
    if notional > max_notional:
        quantity = max_notional / params.entry_price
        notional = max_notional

    margin_required = notional / params.leverage

    logger.info(
        "[PositionSizer] %s %s: qty=%.6f notional=$%.2f risk=$%.2f margin=$%.2f",
        params.symbol,
        params.side,
        quantity,
        notional,
        risk_usd,
        margin_required,
    )

    return PositionResult(
        quantity=quantity,
        notional_usd=notional,
        risk_usd=risk_usd,
        leverage=params.leverage,
        margin_required=margin_required,
    )
