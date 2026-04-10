"""
策略1: BTC01 入场过滤器 (12币种独立配置)

每个币种拥有独立的过滤参数:
- UTC小时排除 (弱胜率时段)
- 多空不对称Omega最低阈值
- 参数来源: V5独立优化后的golden配置

12币种: BTC, ETH, SOL, BNB, XRP, DOGE, ADA, DOT, LINK, LTC, TAO, AAVE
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
    """每币种独立的BTC01过滤器配置。"""
    exclude_hours_utc: list[int] = field(default_factory=lambda: [7, 18, 19])
    omega_min_long: float = 2.85
    omega_min_short: float = 2.85


# ── 12币种独立配置 ──────────────────────────────────────────────
# BTC: 原始btc01参数, 排除6个弱时段, Omega要求最高
# ETH/SOL/BNB/XRP/DOGE: 6币主池, 排除3个弱时段
# ADA/DOT/LINK/LTC: V5新增4币, 独立优化参数
# TAO/AAVE: V5新增2币, 独立优化参数
DEFAULT_CONFIGS: dict[str, Btc01Config] = {
    # ── 原始6币 ──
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
    # ── V5新增4币 (独立优化参数) ──
    "ADAUSDT": Btc01Config(
        exclude_hours_utc=[7, 18, 19],
        omega_min_long=2.80,   # ADA: Omega范围[1.8, 999], 入场阈值更宽松
        omega_min_short=2.80,
    ),
    "DOTUSDT": Btc01Config(
        exclude_hours_utc=[7, 18, 19],
        omega_min_long=2.80,   # DOT: Omega范围[1.6, 999], 宽松入场
        omega_min_short=2.80,
    ),
    "LINKUSDT": Btc01Config(
        exclude_hours_utc=[7, 18, 19],
        omega_min_long=2.80,   # LINK: Omega范围[1.6, 999], 宽松入场
        omega_min_short=2.80,
    ),
    "LTCUSDT": Btc01Config(
        exclude_hours_utc=[7, 18, 19],
        omega_min_long=2.80,   # LTC: Omega范围[1.8, 5.0], 宽松入场
        omega_min_short=2.80,
    ),
    # ── V5新增2币 (TAO/AAVE 独立优化参数) ──
    "TAOUSDT": Btc01Config(
        exclude_hours_utc=[7, 18, 19],
        omega_min_long=2.80,   # TAO: Omega范围[1.8, 999], R/DD=208.3
        omega_min_short=2.80,
    ),
    "AAVEUSDT": Btc01Config(
        exclude_hours_utc=[7, 18, 19],
        omega_min_long=2.80,   # AAVE: Omega范围[1.4, 999], 年化1601%
        omega_min_short=2.80,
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
