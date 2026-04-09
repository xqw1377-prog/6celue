"""
Strategy 1: BTC01 Entry Filter

Filters signals based on:
- UTC hour exclusion (weak win-rate hours)
- Asymmetric Omega minimum for long vs short sides
- Originally designed for BTC but can be adapted per symbol

Config reference: config/strategies/btc01.json
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from core.logic_alignment import SignalResult, SignalType, TradeSide
from core.physics_engine import PhysicsSnapshot
from strategies.base import BaseStrategy, StrategyVerdict, Verdict


@dataclass
class Btc01Config:
    """Per-symbol BTC01-style filter configuration."""
    exclude_hours_utc: list[int] = field(default_factory=lambda: [1, 7, 9, 12, 15, 19])
    omega_min_long: float = 2.92
    omega_min_short: float = 2.90


# Default configs per symbol (BTC uses original btc01, others use relaxed defaults)
DEFAULT_CONFIGS: dict[str, Btc01Config] = {
    "BTCUSDT": Btc01Config(
        exclude_hours_utc=[1, 7, 9, 12, 15, 19],
        omega_min_long=2.92,
        omega_min_short=2.90,
    ),
    "ETHUSDT": Btc01Config(
        exclude_hours_utc=[7, 18, 19],
        omega_min_long=2.85,
        omega_min_short=2.85,
    ),
    "SOLUSDT": Btc01Config(
        exclude_hours_utc=[7, 18, 19],
        omega_min_long=2.85,
        omega_min_short=2.85,
    ),
    "BNBUSDT": Btc01Config(
        exclude_hours_utc=[7, 18, 19],
        omega_min_long=2.85,
        omega_min_short=2.85,
    ),
    "XRPUSDT": Btc01Config(
        exclude_hours_utc=[7, 18, 19],
        omega_min_long=2.85,
        omega_min_short=2.85,
    ),
    "DOGEUSDT": Btc01Config(
        exclude_hours_utc=[7, 18, 19],
        omega_min_long=2.85,
        omega_min_short=2.85,
    ),
}


class Btc01FilterStrategy(BaseStrategy):
    """
    BTC01 entry filter strategy.

    Rejects signals during weak UTC hours and when Omega is below
    asymmetric thresholds for long/short sides.
    """

    def __init__(self, configs: dict[str, Btc01Config] | None = None) -> None:
        self._configs = configs or DEFAULT_CONFIGS

    @property
    def name(self) -> str:
        return "btc01_filter"

    def evaluate(
        self,
        signal: SignalResult,
        snapshot: PhysicsSnapshot,
        symbol: str,
        context: dict[str, Any] | None = None,
    ) -> StrategyVerdict:
        cfg = self._configs.get(symbol.upper(), Btc01Config())

        # Check UTC hour exclusion
        # In backtest mode, use bar timestamp from context instead of wall clock
        ctx = context or {}
        bar_ts = ctx.get("bar_timestamp", 0)
        if bar_ts > 0:
            utc_hour = time.gmtime(bar_ts / 1000).tm_hour
        else:
            utc_hour = time.gmtime().tm_hour
        if utc_hour in cfg.exclude_hours_utc:
            return StrategyVerdict(
                strategy_name=self.name,
                verdict=Verdict.REJECT,
                reason=f"UTC hour {utc_hour} in exclusion list {cfg.exclude_hours_utc}",
            )

        # Omega minimum checks only apply to SINGULARITY signals (high-omega vacuum).
        # GRINDER signals are by definition low-omega edge plays and skip this gate.
        is_singularity = signal.signal_type in (
            SignalType.BUY_SINGULARITY, SignalType.SELL_SINGULARITY,
        )
        if is_singularity:
            # Check Omega minimum for long side
            if signal.side == TradeSide.LONG and snapshot.omega < cfg.omega_min_long:
                return StrategyVerdict(
                    strategy_name=self.name,
                    verdict=Verdict.REJECT,
                    reason=f"Omega {snapshot.omega:.4f} < omega_min_long {cfg.omega_min_long}",
                )

            # Check Omega minimum for short side
            if signal.side == TradeSide.SHORT and snapshot.omega < cfg.omega_min_short:
                return StrategyVerdict(
                    strategy_name=self.name,
                    verdict=Verdict.REJECT,
                    reason=f"Omega {snapshot.omega:.4f} < omega_min_short {cfg.omega_min_short}",
                )

        return StrategyVerdict(
            strategy_name=self.name,
            verdict=Verdict.PASS,
            reason="BTC01 filter passed",
        )
