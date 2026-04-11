"""
策略6: 双轴PnL管理器 (V5 统一版本)

轴1 - 压强驱动仓位计算:
  - 基于Omega压强的指数仓位缩放
  - Omega < 真空阈值 -> 半仓; Omega越高 -> 仓位越大 (上限封顶)

轴2 - 分层止盈 + 动态止损:
  - Tier 1 (期望移动的50%): 减仓30% + 止损移到入场价(保本)
  - Tier 2 (期望移动的100%): 全部平仓
  - ATR基础止损: 取ATR止损和4H止损中更紧的一个

注意: Omega溩散检测已移至trading_agent.py统一处理,
      此处仅保留入场前的Omega评估。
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
    OMEGA_VACUUM_THRESHOLD,
    TIER1_PNL_PCT,
    TIER1_REDUCE_PCT,
    TIER2_PNL_PCT,
    TIER2_REDUCE_PCT,
)
from strategies.base import BaseStrategy, StrategyVerdict, Verdict


@dataclass
class TakeProfitTier:
    """止盈分层配置。"""
    name: str
    pnl_percentage: float       # % of expected move
    reduce_position: float      # % to close
    stop_loss_action: str       # "move_to_entry" or "close_all"


@dataclass
class PnlPlan:
    """完整的PnL管理计划。"""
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
    双轴PnL管理策略。

    轴1: 压强驱动仓位计算 (基于Omega的指数缩放)
    轴2: 分层止盈 + ATR动态止损
    """

    def __init__(
        self,
        tiers: list[TakeProfitTier] | None = None,
        leverage: int = DEFAULT_LEVERAGE,
    ) -> None:
        self._tiers = tiers or DEFAULT_TIERS
        self._leverage = leverage
        # 记录每币种Omega历史 (用于入场前评估)
        self._omega_history: dict[str, list[float]] = {}

    @property
    def name(self) -> str:
        return "pnl_manager"

    def record_omega(self, symbol: str, omega: float) -> None:
        """记录Omega历史 (用于入场前评估)。"""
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

        # ── 轴1: 压强驱动仓位计算 ──
        position_size = self._compute_position_size(snapshot.omega)
        position_multiplier = position_size / BASE_POSITION_SIZE if BASE_POSITION_SIZE > 0 else 1.0

        # ── 轴2: ATR动态止损调整 (先于TP计算, 确保TP基于实际风险距离) ──
        adjusted_sl = self._compute_atr_stop(signal, snapshot)

        # ── 计算分层止盈目标价 (基于ATR调整后的实际SL) ──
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
        """
        压强驱动仓位计算。

        Omega < 真空阈值 -> 半仓 (保守)
        Omega >= 真空阈值 -> 指数放大 (封顶于MAX_POSITION_SIZE)
        """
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
        """
        计算分层止盈目标价。

        基于实际风险距离(entry - adjusted_SL)的倍数:
        - Tier 1: risk_distance * 2 * 50% = 1R处
        - Tier 2: risk_distance * 2 * 100% = 2R处

        使用ATR调整后的止损 (adjusted_sl) 而非原始信号止损,
        确保TP目标与实际交易风险距离一致。
        """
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
        """
        ATR动态止损。

        计算: 入场价 +/- ATR(14) * ATR倍数
        选择: 取ATR止损和4H止损中更紧(更近入场价)的一个
        """
        if snapshot.atr_14 <= 0 or signal.entry_price <= 0:
            return signal.stop_loss

        atr_distance = snapshot.atr_14 * ATR_MULTIPLIER

        if signal.side == TradeSide.LONG:
            atr_sl = signal.entry_price - atr_distance
        elif signal.side == TradeSide.SHORT:
            atr_sl = signal.entry_price + atr_distance
        else:
            return signal.stop_loss

        # 取ATR止损和4H止损中更紧(更近入场价)的一个
        if signal.side == TradeSide.LONG:
            return max(atr_sl, signal.stop_loss) if signal.stop_loss > 0 else atr_sl
        else:
            return min(atr_sl, signal.stop_loss) if signal.stop_loss > 0 else atr_sl

    def reset(self) -> None:
        self._omega_history.clear()
