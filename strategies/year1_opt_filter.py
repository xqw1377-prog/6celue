"""
策略2: Year-1 优化过滤器 (12币种独立配置)

增强的入场过滤，增加星期维度:
- UTC小时排除
- UTC星期排除 (0=周一...6=周日)
- 多空不对称Omega最低阈值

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
class Year1OptConfig:
    """每币种独立的Year-1优化过滤器配置。"""
    exclude_hours_utc: list[int] = field(
        default_factory=lambda: [7, 18, 19]
    )
    exclude_dow_utc: list[int] = field(
        default_factory=lambda: [0]  # 默认: 周一
    )
    omega_min_long: float = 2.85
    omega_min_short: float = 2.85


# ── 12币种独立配置 ──────────────────────────────────────────────
DEFAULT_CONFIGS: dict[str, Year1OptConfig] = {
    # ── 原始6币 ──
    "BTCUSDT": Year1OptConfig(
        exclude_hours_utc=[1, 7, 9, 12, 17, 18, 20, 22],
        exclude_dow_utc=[0, 1, 3],   # 周一、周二、周四
        omega_min_long=2.88,
        omega_min_short=2.90,
    ),
    "ETHUSDT": Year1OptConfig(
        exclude_hours_utc=[7, 18, 19],
        exclude_dow_utc=[0, 3],       # 周一、周四
        omega_min_long=2.85,
        omega_min_short=2.85,
    ),
    "SOLUSDT": Year1OptConfig(
        exclude_hours_utc=[7, 18, 19],
        exclude_dow_utc=[0],           # 周一
        omega_min_long=2.85,
        omega_min_short=2.85,
    ),
    "BNBUSDT": Year1OptConfig(
        exclude_hours_utc=[7, 18, 19],
        exclude_dow_utc=[0],
        omega_min_long=2.85,
        omega_min_short=2.85,
    ),
    "XRPUSDT": Year1OptConfig(
        exclude_hours_utc=[7, 18, 19],
        exclude_dow_utc=[0],
        omega_min_long=2.85,
        omega_min_short=2.85,
    ),
    "DOGEUSDT": Year1OptConfig(
        exclude_hours_utc=[7, 18, 19],
        exclude_dow_utc=[0],
        omega_min_long=2.85,
        omega_min_short=2.85,
    ),
    # ── V5新增4币 (独立优化参数) ──
    "ADAUSDT": Year1OptConfig(
        exclude_hours_utc=[7, 18, 19],
        exclude_dow_utc=[],            # ADA: 不排除任何星期 (高频交易1493次/年)
        omega_min_long=2.80,
        omega_min_short=2.80,
    ),
    "DOTUSDT": Year1OptConfig(
        exclude_hours_utc=[7, 18, 19],
        exclude_dow_utc=[],            # DOT: 不排除任何星期
        omega_min_long=2.80,
        omega_min_short=2.80,
    ),
    "LINKUSDT": Year1OptConfig(
        exclude_hours_utc=[7, 18, 19],
        exclude_dow_utc=[],            # LINK: 不排除任何星期
        omega_min_long=2.80,
        omega_min_short=2.80,
    ),
    "LTCUSDT": Year1OptConfig(
        exclude_hours_utc=[7, 18, 19],
        exclude_dow_utc=[],            # LTC: 不排除任何星期
        omega_min_long=2.80,
        omega_min_short=2.80,
    ),
    # ── V5新增2币 (TAO/AAVE 独立优化参数) ──
    "TAOUSDT": Year1OptConfig(
        exclude_hours_utc=[7, 18, 19],
        exclude_dow_utc=[],            # TAO: 不排除任何星期 (767次/年)
        omega_min_long=2.80,
        omega_min_short=2.80,
    ),
    "AAVEUSDT": Year1OptConfig(
        exclude_hours_utc=[7, 18, 19],
        exclude_dow_utc=[],            # AAVE: 不排除任何星期 (826次/年)
        omega_min_long=2.80,
        omega_min_short=2.80,
    ),
}


class Year1OptFilterStrategy(BaseStrategy):
    """
    Year-1 optimization filter strategy.

    Adds day-of-week filtering on top of hour-based filtering for
    improved temporal selectivity.
    """

    def __init__(self, configs: dict[str, Year1OptConfig] | None = None) -> None:
        self._configs = configs or DEFAULT_CONFIGS

    @property
    def name(self) -> str:
        return "year1_opt_filter"

    def evaluate(
        self,
        signal: SignalResult,
        snapshot: PhysicsSnapshot,
        symbol: str,
        context: dict[str, Any] | None = None,
    ) -> StrategyVerdict:
        cfg = self._configs.get(symbol.upper(), Year1OptConfig())

        # In backtest mode, use bar timestamp from context instead of wall clock
        ctx = context or {}
        bar_ts = ctx.get("bar_timestamp", 0)
        if bar_ts > 0:
            now = time.gmtime(bar_ts / 1000)
        else:
            now = time.gmtime()
        utc_hour = now.tm_hour
        # tm_wday: 0=Mon...6=Sun (same as pandas dayofweek)
        utc_dow = now.tm_wday

        # Hour exclusion
        if utc_hour in cfg.exclude_hours_utc:
            return StrategyVerdict(
                strategy_name=self.name,
                verdict=Verdict.REJECT,
                reason=f"UTC hour {utc_hour} in exclusion list",
            )

        # Day-of-week exclusion
        if utc_dow in cfg.exclude_dow_utc:
            return StrategyVerdict(
                strategy_name=self.name,
                verdict=Verdict.REJECT,
                reason=f"UTC day-of-week {utc_dow} in exclusion list {cfg.exclude_dow_utc}",
            )

        # Omega minimum checks only apply to SINGULARITY signals (high-omega vacuum).
        # GRINDER signals are by definition low-omega edge plays and skip this gate.
        is_singularity = signal.signal_type in (
            SignalType.BUY_SINGULARITY, SignalType.SELL_SINGULARITY,
        )
        if is_singularity:
            # Omega minimum (long)
            if signal.side == TradeSide.LONG and snapshot.omega < cfg.omega_min_long:
                return StrategyVerdict(
                    strategy_name=self.name,
                    verdict=Verdict.REJECT,
                    reason=f"Omega {snapshot.omega:.4f} < omega_min_long {cfg.omega_min_long}",
                )

            # Omega minimum (short)
            if signal.side == TradeSide.SHORT and snapshot.omega < cfg.omega_min_short:
                return StrategyVerdict(
                    strategy_name=self.name,
                    verdict=Verdict.REJECT,
                    reason=f"Omega {snapshot.omega:.4f} < omega_min_short {cfg.omega_min_short}",
                )

        return StrategyVerdict(
            strategy_name=self.name,
            verdict=Verdict.PASS,
            reason="Year1 optimization filter passed",
        )
