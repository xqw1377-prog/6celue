"""
Risk Management Module for V5 Trading System

This module provides risk management functions to ensure that the total risk across all positions
does not exceed the maximum allowed risk percentage of total assets.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Dict, Optional


@dataclass
class PositionRisk:
    """Risk information for a single position"""
    symbol: str
    risk_usd: float  # Risk amount in USD
    position_size: float  # Position size in base currency
    entry_price: float  # Entry price
    stop_loss: float  # Stop loss price
    leverage: int  # Leverage used


class RiskManager:
    """Risk manager to control total portfolio risk"""

    def __init__(self, max_total_risk_pct: float = 0.5):
        """
        Initialize the risk manager

        Args:
            max_total_risk_pct: Maximum total risk percentage of total assets (default: 50%)
        """
        self.max_total_risk_pct = max_total_risk_pct
        self.positions: Dict[str, PositionRisk] = {}

    def add_position(self, position: PositionRisk) -> bool:
        """
        Add a new position to the risk manager

        Args:
            position: Position risk information

        Returns:
            bool: True if the position can be added without exceeding total risk limit, False otherwise
        """
        self.positions[position.symbol] = position
        return True

    def remove_position(self, symbol: str) -> None:
        """
        Remove a position from the risk manager

        Args:
            symbol: Symbol of the position to remove
        """
        if symbol in self.positions:
            del self.positions[symbol]

    def check_total_risk(self, total_assets: float, new_risk_usd: float = 0.0) -> bool:
        """
        Check if adding a new position would exceed the total risk limit

        Args:
            total_assets: Total account assets in USD
            new_risk_usd: Risk amount of the new position in USD

        Returns:
            bool: True if total risk is within limit, False otherwise
        """
        current_total_risk = sum(p.risk_usd for p in self.positions.values())
        total_risk_with_new = current_total_risk + new_risk_usd
        max_allowed_risk = total_assets * self.max_total_risk_pct

        return total_risk_with_new <= max_allowed_risk

    def get_total_risk(self) -> float:
        """
        Get the current total risk across all positions

        Returns:
            float: Total risk in USD
        """
        return sum(p.risk_usd for p in self.positions.values())

    def get_total_risk_pct(self, total_assets: float) -> float:
        """
        Get the current total risk as a percentage of total assets

        Args:
            total_assets: Total account assets in USD

        Returns:
            float: Total risk percentage
        """
        if total_assets == 0:
            return 0.0
        return (self.get_total_risk() / total_assets) * 100

    def get_position_risk(self, symbol: str) -> Optional[PositionRisk]:
        """
        Get risk information for a specific position

        Args:
            symbol: Symbol of the position

        Returns:
            Optional[PositionRisk]: Position risk information if found, None otherwise
        """
        return self.positions.get(symbol)
