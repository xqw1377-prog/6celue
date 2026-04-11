"""
独立交易Agent: 每个币种一个实例 (V5 统一版本)

每个Agent独立运行:
1. 拥有自己的PhysicsEngine滚动K线窗口
2. 每根K线跑全部6个策略
3. 独立管理仓位状态和连亏冷却
4. 通过共享的币安客户端独立下单

交易流程:
  信号生成 -> 6策略过滤 -> 仓位计算 -> 开仓执行 -> 持仓监控 -> 止损/止盈/平仓

止损逻辑:
  - ATR基础止损: 入场价 +/- ATR * 止损倍数
  - Omega溩散紧急退出: Omega从真空阈值上方突然跌至崩溃线以下

止盈逻辑 (分层收割):
  - Tier 1 (期望移动的50%): 减仓30% + 止损移到入场价(保本)
  - Tier 2 (期望移动的100%): 全部平仓
"""

from __future__ import annotations

import asyncio
import copy
import json
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from core.logic_alignment import SignalResult, SignalType, TradeSide, compute_signal
from core.physics_engine import PhysicsEngine, PhysicsSnapshot
from core.truth import (
    DEFAULT_LEVERAGE,
    OMEGA_COLLAPSE_THRESHOLD,
    OMEGA_COLLAPSE_WINDOW_MIN,
    OMEGA_VACUUM_THRESHOLD,
    POLL_INTERVAL_S,
    TIER1_REDUCE_PCT,
)
from exchange.binance_client import BinanceClient, OrderResult
from risk.position_sizer import PositionParams, PositionResult, compute_position
from risk.streak_cooldown import StreakStateManager
from strategies.base import BaseStrategy, StrategyVerdict, Verdict

logger = logging.getLogger(__name__)


@dataclass
class AgentConfig:
    """Configuration for a single trading agent."""
    symbol: str = "BTCUSDT"
    leverage: int = DEFAULT_LEVERAGE
    dry_run: bool = True
    risk_per_trade_pct: float = 0.015
    max_trade_pct: float = 0.25          # Max single trade = 25% of coin's allocated capital
    allocated_balance: float = 0.0       # Per-coin allocated balance (set by fund allocator)
    min_bars_before_trading: int = 100   # Need enough bars to compute physics


@dataclass
class AgentPosition:
    """Current position state."""
    is_open: bool = False
    side: str = ""
    entry_price: float = 0.0
    quantity: float = 0.0
    remaining_quantity: float = 0.0  # Tracks remaining after partial closes
    stop_loss: float = 0.0
    take_profit_targets: list[float] = field(default_factory=list)
    tp_tiers_hit: list[bool] = field(default_factory=list)  # Track which TP tiers triggered
    signal_id: str = ""
    opened_at: float = 0.0
    realized_pnl: float = 0.0   # Accumulated PnL from partial closes
    pnl_usd: float = 0.0        # Total PnL = realized + unrealized


class TradingAgent:
    """
    Independent per-symbol trading agent.

    Lifecycle:
    1. Initialize with symbol and strategies
    2. Feed kline bars via on_kline()
    3. Agent computes physics -> signal -> strategy pipeline
    4. If all strategies pass, execute trade via Binance client
    5. Manage position (stop-loss, take-profit tiers)
    """

    def __init__(
        self,
        config: AgentConfig,
        strategies: list[BaseStrategy],
        binance_client: BinanceClient,
        streak_manager: StreakStateManager,
    ) -> None:
        self._config = config
        self._strategies = strategies
        self._client = binance_client
        self._streak = streak_manager
        self._physics = PhysicsEngine()
        self._position = AgentPosition()
        self._signal_counter = 0
        self._logger = logging.getLogger(f"agent.{config.symbol}")
        self._last_signal: SignalResult | None = None
        self._initialized = False
        # Omega history for collapse detection during open positions
        self._omega_history: list[float] = []

    @property
    def symbol(self) -> str:
        return self._config.symbol

    @property
    def position(self) -> AgentPosition:
        return self._position

    @property
    def is_ready(self) -> bool:
        """Agent has enough bars to start trading."""
        return self._physics.bar_count >= self._config.min_bars_before_trading

    async def initialize(self) -> None:
        """Initialize the agent: set leverage, load historical klines."""
        sym = self._config.symbol
        self._logger.info("[%s] Initializing agent, leverage=%dx", sym, self._config.leverage)

        if not self._config.dry_run:
            try:
                await self._client.set_leverage(sym, self._config.leverage)
                self._logger.info("[%s] Leverage set to %dx", sym, self._config.leverage)
            except Exception as e:
                self._logger.error("[%s] Failed to set leverage: %s", sym, e)

        # Load historical klines to warm up physics engine
        try:
            klines = await self._client.get_klines(sym, interval="3m", limit=500)
            for bar in klines:
                self._physics.update(bar)
            self._logger.info(
                "[%s] Loaded %d historical bars, physics ready=%s",
                sym, len(klines), self.is_ready,
            )
        except Exception as e:
            self._logger.error("[%s] Failed to load historical klines: %s", sym, e)

        self._initialized = True

    async def on_kline(self, symbol: str, bar: dict[str, Any]) -> None:
        """
        处理WebSocket推送的新K线。

        这是每根3分钟K线的主入口。
        流程: K线接收 -> 物理引擎更新 -> 信号生成 -> 策略评估 -> 交易执行
        """
        if symbol.upper() != self._config.symbol:
            return

        # ── 第1步: K线分流 ──
        # 只有收盘K线才能进入物理引擎的滚动窗口;
        # 中间tick仅用于持仓监控(止损/止盈检查), 不污染K线历史。
        is_closed = bar.get("is_closed", False)
        if is_closed:
            snapshot = self._physics.update(bar)
        else:
            # Use latest snapshot with updated close price for monitoring
            snapshot = self._physics.latest
            if snapshot is None:
                return
            # Create a lightweight copy with the tick's close price
            snapshot = copy.copy(snapshot)
            snapshot.close = bar.get("close", snapshot.close)
            await self._monitor_position(snapshot, is_closed=False)
            return

        if not self.is_ready:
            return

        # ── 第2步: 信号生成 ──
        # 物理引擎计算Omega/Kappa/Entity等指标, 生成交易信号
        signal = compute_signal(snapshot)
        self._last_signal = signal

        # ── 第3步: 状态分流 ──
        # 有持仓 -> 监控止损/止盈/Omega溩散
        if self._position.is_open:
            await self._monitor_position(snapshot, is_closed=True)
            return

        # 无持仓 + 有可操作信号 -> 评估并执行开仓
        if signal.is_actionable:
            await self._evaluate_and_execute(signal, snapshot)

    async def _evaluate_and_execute(
        self, signal: SignalResult, snapshot: PhysicsSnapshot
    ) -> None:
        """
        第4步: 6策略管线过滤 + 触发交易。

        信号必须通过所有6个策略才能执行开仓:
        1. btc01_filter   - UTC小时+Omega阈值过滤
        2. year1_opt      - 星期+小时+Omega过滤
        3. interceptor    - 压强/一致性/流动性三闸
        4. omega_weights  - Omega因子权重
        5. evolution      - 逻辑自噬进化反馈
        6. pnl_manager    - 仓位计算+止盈分层

        任何一个策略REJECT即封杀当前信号。
        """
        sym = self._config.symbol

        # ── 检查连亏冷却期 ──
        can_enter, cooldown_reason = self._streak.can_enter(sym)
        if not can_enter:
            self._logger.info("[%s] 冷却期拦截: %s", sym, cooldown_reason)
            return

        # ── 收集市场上下文 (funding rate, 深度等) ──
        context = await self._gather_context()

        # ── 遍历所有6个策略进行评估 ──
        verdicts: list[StrategyVerdict] = []
        position_multiplier = 1.0
        adjusted_stop_loss = signal.stop_loss
        take_profit_targets: list[float] = []
        rejected = False

        for strategy in self._strategies:
            verdict = strategy.evaluate(signal, snapshot, sym, context)
            verdicts.append(verdict)

            if verdict.verdict == Verdict.REJECT:
                self._logger.info(
                    "[%s] 被 %s 拒绝: %s",
                    sym, verdict.strategy_name, verdict.reason,
                )
                rejected = True
                break

            # 累积策略调整 (仓位倍数/止损/止盈目标)
            position_multiplier *= verdict.position_multiplier
            if verdict.adjusted_stop_loss is not None:
                adjusted_stop_loss = verdict.adjusted_stop_loss
            if verdict.take_profit_targets:
                take_profit_targets = verdict.take_profit_targets

        if rejected:
            return

        # ── 全部策略通过, 触发开仓 ──
        self._signal_counter += 1
        signal_id = f"{sym}_{self._signal_counter}_{int(time.time())}"

        self._logger.info(
            "[%s] ALL STRATEGIES PASSED: signal=%s side=%s omega=%.4f multiplier=%.2f",
            sym, signal.signal_type.value, signal.side.value,
            snapshot.omega, position_multiplier,
        )

        await self._execute_entry(
            signal=signal,
            snapshot=snapshot,
            signal_id=signal_id,
            position_multiplier=position_multiplier,
            stop_loss=adjusted_stop_loss,
            take_profit_targets=take_profit_targets,
        )

    async def _execute_entry(
        self,
        signal: SignalResult,
        snapshot: PhysicsSnapshot,
        signal_id: str,
        position_multiplier: float,
        stop_loss: float,
        take_profit_targets: list[float],
    ) -> None:
        """
        第5步: 执行开仓。

        流程:
        1. 计算仓位大小 (基于分配资金 + 风险百分比 + 单笔上限)
        2. 下市价单 (BUY/SELL)
        3. 下止损单 (STOP_MARKET, reduceOnly)
        4. 下止盈单 (TAKE_PROFIT_MARKET, reduceOnly)
        5. 更新本地持仓状态
        """
        sym = self._config.symbol

        # ── 计算仓位大小 ──
        # 优先使用资金分配器设定的每币种配额, 否则回退到总账户余额
        balance = 0.0
        if self._config.allocated_balance > 0:
            balance = self._config.allocated_balance
        elif not self._config.dry_run:
            try:
                balance = await self._client.get_usdt_balance()
            except Exception as e:
                self._logger.error("[%s] Failed to get balance: %s", sym, e)
                return
        else:
            balance = 10000.0 / 12  # Dry-run: equal split across 12 coins

        pos_params = PositionParams(
            symbol=sym,
            side=signal.side.value,
            entry_price=signal.entry_price,
            stop_loss=stop_loss,
            available_balance=balance,
            leverage=self._config.leverage,
            risk_per_trade_pct=self._config.risk_per_trade_pct,
            max_trade_pct=self._config.max_trade_pct,
            position_multiplier=position_multiplier,
        )
        pos_result = compute_position(pos_params)

        if pos_result.quantity <= 0:
            self._logger.warning("[%s] Position size is zero, skipping", sym)
            return

        order_side = "BUY" if signal.side == TradeSide.LONG else "SELL"

        self._logger.info(
            "[%s] EXECUTING %s: qty=%.6f entry=%.4f sl=%.4f leverage=%dx id=%s",
            sym, order_side, pos_result.quantity, signal.entry_price,
            stop_loss, self._config.leverage, signal_id,
        )

        # 实际入场价: 实盘用成交均价, dry-run用信号价
        actual_entry_price = signal.entry_price

        if self._config.dry_run:
            self._logger.info("[%s] DRY RUN - no order placed", sym)
        else:
            # Place market order
            order = await self._client.place_market_order(
                sym, order_side, pos_result.quantity
            )
            if order.error:
                self._logger.error("[%s] Order failed: %s", sym, order.error)
                return
            # 使用交易所实际成交均价 (含滑点)
            if order.avg_price and order.avg_price > 0:
                actual_entry_price = order.avg_price
            self._logger.info(
                "[%s] Order filled: id=%d status=%s avg_price=%.4f (signal=%.4f)",
                sym, order.order_id, order.status, actual_entry_price, signal.entry_price,
            )

            # Place stop-loss order
            sl_side = "SELL" if signal.side == TradeSide.LONG else "BUY"
            sl_order = await self._client.place_stop_market_order(
                sym, sl_side, pos_result.quantity, stop_loss
            )
            if sl_order.error:
                self._logger.error("[%s] SL order failed: %s", sym, sl_order.error)

            # Place take-profit orders
            for i, tp_price in enumerate(take_profit_targets):
                tp_side = sl_side
                tp_qty = pos_result.quantity * (TIER1_REDUCE_PCT if i == 0 else (1.0 - TIER1_REDUCE_PCT))
                tp_order = await self._client.place_take_profit_market_order(
                    sym, tp_side, tp_qty, tp_price
                )
                if tp_order.error:
                    self._logger.error(
                        "[%s] TP order %d failed: %s", sym, i + 1, tp_order.error
                    )

        # ── 更新本地持仓状态 ──
        self._position = AgentPosition(
            is_open=True,
            side=order_side,
            entry_price=actual_entry_price,
            quantity=pos_result.quantity,
            remaining_quantity=pos_result.quantity,
            stop_loss=stop_loss,
            take_profit_targets=take_profit_targets,
            tp_tiers_hit=[False] * len(take_profit_targets),
            signal_id=signal_id,
            opened_at=time.time(),
        )
        # Reset omega history for fresh collapse detection
        self._omega_history.clear()

    def _detect_omega_collapse(self) -> bool:
        """
        检测Omega溩散 (压强崩溃)。

        触发条件: 近期Omega从真空阈值以上突然跌至崩溃阈值以下。
        作用: 持仓期间紧急退出, 防止市场突变造成更大亏损。
        """
        if len(self._omega_history) < OMEGA_COLLAPSE_WINDOW_MIN:
            return False
        recent = self._omega_history[-OMEGA_COLLAPSE_WINDOW_MIN:]
        if len(recent) < 2:
            return False
        peak = max(recent[:-1])
        current = recent[-1]
        return peak >= OMEGA_VACUUM_THRESHOLD and current <= OMEGA_COLLAPSE_THRESHOLD

    async def _partial_close(self, quantity: float, current_price: float, reason: str) -> bool:
        """Close a partial amount of the current position. Returns True on success."""
        sym = self._config.symbol
        if not self._config.dry_run:
            close_side = "SELL" if self._position.side == "BUY" else "BUY"
            order = await self._client.place_market_order(sym, close_side, quantity)
            if order.error:
                self._logger.error("[%s] Partial close failed: %s", sym, order.error)
                return False
        # Accumulate realized PnL from this partial close (mirrors backtest logic)
        if self._position.side == "BUY":
            partial_pnl = (current_price - self._position.entry_price) * quantity
        else:
            partial_pnl = (self._position.entry_price - current_price) * quantity
        self._position.realized_pnl += partial_pnl
        self._position.remaining_quantity -= quantity
        self._logger.info(
            "[%s] PARTIAL CLOSE (%.0f%%): qty=%.6f remaining=%.6f realized_pnl=%.4f reason=%s",
            sym, (quantity / self._position.quantity) * 100,
            quantity, self._position.remaining_quantity, partial_pnl, reason,
        )
        return True

    async def _monitor_position(self, snapshot: PhysicsSnapshot, *, is_closed: bool = True) -> None:
        """
        第6步: 持仓监控 (止损/止盈/紧急退出)。

        检查顺序 (优先级从高到低):
        1. Omega溩散紧急退出 (最高优先级, 仅收盘K线更新)
        2. 止损价格触发 (每tick检查)
        3. 分层止盈 (每tick检查: Tier 1: 减仓+保本, Tier 2: 全平)
        4. 更新未实现PnL

        参数:
            is_closed: 是否为收盘K线。只有收盘K线才更新Omega历史,
                       中间tick的omega是上一根K线的过期值, 会稀释溩散检测。
        """
        if not self._position.is_open:
            return

        sym = self._config.symbol
        current_price = snapshot.close

        # ── 更新总PnL = 已实现(部分平仓) + 未实现(剩余仓位), 与回测逻辑一致 ──
        if self._position.side == "BUY":
            unrealized = (current_price - self._position.entry_price) * self._position.remaining_quantity
        else:
            unrealized = (self._position.entry_price - current_price) * self._position.remaining_quantity
        self._position.pnl_usd = self._position.realized_pnl + unrealized

        # ── 记录Omega历史 (仅收盘K线, 避免中间tick的过期omega稀释检测窗口) ──
        if is_closed:
            self._omega_history.append(snapshot.omega)
            if len(self._omega_history) > 20:
                self._omega_history = self._omega_history[-20:]

        # ── 检查1: Omega溩散紧急退出 (最高优先级) ──
        if is_closed and self._detect_omega_collapse():
            self._logger.info(
                "[%s] OMEGA COLLAPSE detected: emergency exit (omega=%.4f)",
                sym, snapshot.omega,
            )
            await self._close_position("omega_collapse")
            return

        # ── 检查2: 止损价格触发 ──
        if self._position.side == "BUY":
            if current_price <= self._position.stop_loss:
                self._logger.info("[%s] STOP-LOSS HIT at %.4f", sym, current_price)
                await self._close_position("sl")
                return
        else:  # SELL
            if current_price >= self._position.stop_loss:
                self._logger.info("[%s] STOP-LOSS HIT at %.4f", sym, current_price)
                await self._close_position("sl")
                return

        # ── 检查3: 分层止盈 ──
        for i, tp in enumerate(self._position.take_profit_targets):
            if i >= len(self._position.tp_tiers_hit) or self._position.tp_tiers_hit[i]:
                continue  # Already triggered or invalid

            tp_hit = False
            if self._position.side == "BUY" and current_price >= tp:
                tp_hit = True
            elif self._position.side == "SELL" and current_price <= tp:
                tp_hit = True

            if tp_hit:
                if i == 0:
                    # Tier 1: 减仓30% + 止损移到入场价(保本)
                    reduce_qty = self._position.quantity * TIER1_REDUCE_PCT
                    if reduce_qty > 0 and self._position.remaining_quantity > reduce_qty:
                        self._logger.info(
                            "[%s] TIER 1 HIT at %.4f: reducing 30%%, SL -> entry",
                            sym, current_price,
                        )
                        # Cancel ALL exchange orders FIRST to prevent race condition
                        # where exchange TP order fills simultaneously with our partial close
                        if not self._config.dry_run:
                            try:
                                await self._client.cancel_all_orders(sym)
                            except Exception as e:
                                self._logger.error("[%s] Failed to cancel orders before partial close: %s", sym, e)
                        success = await self._partial_close(reduce_qty, current_price, "tier1_reduce_30pct")
                        if not success:
                            # Partial close failed — do NOT mark tier as hit,
                            # do NOT move SL. Re-place original SL/TP orders that were cancelled.
                            self._logger.warning("[%s] Tier 1 partial close failed, re-placing original SL", sym)
                            if not self._config.dry_run:
                                try:
                                    sl_side = "SELL" if self._position.side == "BUY" else "BUY"
                                    await self._client.place_stop_market_order(
                                        sym, sl_side, self._position.remaining_quantity,
                                        self._position.stop_loss,
                                    )
                                except Exception as e:
                                    self._logger.error(
                                        "[%s] CRITICAL: Failed to re-place SL after partial close failure: %s", sym, e
                                    )
                            continue
                        # Only mark tier as done AFTER confirmed partial close
                        self._position.tp_tiers_hit[i] = True
                        # Move stop-loss to entry price (breakeven)
                        self._position.stop_loss = self._position.entry_price
                        # Place new SL order at breakeven
                        if not self._config.dry_run:
                            try:
                                sl_side = "SELL" if self._position.side == "BUY" else "BUY"
                                await self._client.place_stop_market_order(
                                    sym, sl_side, self._position.remaining_quantity,
                                    self._position.entry_price,
                                )
                            except Exception as e:
                                self._logger.error("[%s] Failed to place new SL at breakeven: %s", sym, e)
                        # Re-place Tier 2 TP order for remaining quantity
                        if not self._config.dry_run and len(self._position.take_profit_targets) > 1:
                            try:
                                tp2_price = self._position.take_profit_targets[1]
                                tp_side = "SELL" if self._position.side == "BUY" else "BUY"
                                await self._client.place_take_profit_market_order(
                                    sym, tp_side, self._position.remaining_quantity, tp2_price,
                                )
                                self._logger.info(
                                    "[%s] Re-placed Tier 2 TP at %.4f for qty=%.6f",
                                    sym, tp2_price, self._position.remaining_quantity,
                                )
                            except Exception as e:
                                self._logger.error("[%s] Failed to re-place Tier 2 TP: %s", sym, e)
                else:
                    # Tier 2+: 全部平仓
                    self._logger.info(
                        "[%s] TIER %d HIT at %.4f: closing all remaining",
                        sym, i + 1, current_price,
                    )
                    await self._close_position("tp")
                    return

        # (PnL already updated at top of _monitor_position)

    async def _close_position(self, outcome: str) -> None:
        """
        平仓并记录结果。

        outcome 取值: 'sl'(止损), 'tp'(止盈), 'omega_collapse'(溩散退出)
        流程: 取消所有挂单 -> 平仓 -> 记录连胜连亏 -> 重置Agent状态

        如果交易所平仓失败, 尝试补下止损单保护仓位, 并保留本地状态
        以便后续tick继续监控。
        """
        sym = self._config.symbol
        exchange_close_ok = True

        if not self._config.dry_run:
            cancel_ok = False
            try:
                cancel_result = await self._client.cancel_all_orders(sym)
                # Check if the API actually succeeded (not just no exception)
                if isinstance(cancel_result, dict) and cancel_result.get("code", 0) < 0:
                    self._logger.error("[%s] Cancel orders API error: %s", sym, cancel_result)
                else:
                    cancel_ok = True
            except Exception as e:
                self._logger.error("[%s] Failed to cancel orders: %s", sym, e)

            try:
                result = await self._client.close_position(sym)
                if result is None:
                    # close_position returns None when get_position fails (API error)
                    self._logger.warning("[%s] close_position returned None — treating as failure", sym)
                    exchange_close_ok = False
                elif result.error:
                    self._logger.error("[%s] Close position failed: %s", sym, result.error)
                    exchange_close_ok = False
            except Exception as e:
                self._logger.error("[%s] Error closing position: %s", sym, e)
                exchange_close_ok = False

            if not exchange_close_ok and not cancel_ok:
                # Both cancel and close failed — exchange state is unknown.
                # Keep position state intact so agent continues monitoring.
                # Original SL/TP orders may still be active on exchange.
                self._logger.error(
                    "[%s] CRITICAL: Both cancel and close failed — keeping local position state for continued monitoring",
                    sym,
                )
                return

            if not exchange_close_ok and cancel_ok:
                # Exchange close failed but we already cancelled protective orders.
                # Re-place a stop-loss to protect the still-open exchange position.
                self._logger.warning(
                    "[%s] Close failed after orders cancelled — re-placing SL at %.4f",
                    sym, self._position.stop_loss,
                )
                try:
                    sl_side = "SELL" if self._position.side == "BUY" else "BUY"
                    await self._client.place_stop_market_order(
                        sym, sl_side, self._position.remaining_quantity,
                        self._position.stop_loss,
                    )
                except Exception as e:
                    self._logger.error(
                        "[%s] CRITICAL: Failed to re-place SL after close failure: %s", sym, e
                    )
                # Keep position state intact so agent continues monitoring
                return

        self._logger.info(
            "[%s] POSITION CLOSED: outcome=%s pnl=%.4f entry=%.4f id=%s",
            sym, outcome, self._position.pnl_usd,
            self._position.entry_price, self._position.signal_id,
        )

        # Record outcome for streak tracking
        self._streak.record_outcome(sym, outcome)

        # Record for evolution engine
        for strategy in self._strategies:
            if hasattr(strategy, "record_outcome"):
                strategy.record_outcome(sym, self._position.pnl_usd > 0)

        # Reset position and omega history
        self._position = AgentPosition()
        self._omega_history.clear()

    async def sync_position_from_exchange(self) -> None:
        """
        断网重连后仓位同步: 查询币安实际持仓, 与本地状态对账。

        处理4种情况:
        1. 本地有仓位 + 交易所无仓位 → 断网期间止盈/止损已触发, 关闭本地仓位
        2. 本地有仓位 + 交易所仓位量 < 本地 → 部分平仓已执行(如Tier1), 同步数量
        3. 本地有仓位 + 交易所仓位量一致 → 一切正常, 更新PnL
        4. 本地无仓位 + 交易所有仓位 → 外部开仓或状态丢失, 记录警告

        同步后检查挂单状态, 确保止损/止盈单仍在交易所。
        """
        sym = self._config.symbol

        if self._config.dry_run:
            self._logger.info("[%s] SYNC: dry-run模式, 跳过仓位同步", sym)
            return

        try:
            exchange_pos = await self._client.get_position(sym)
        except Exception as e:
            self._logger.error("[%s] SYNC: 查询交易所持仓失败: %s", sym, e)
            return

        exchange_qty = 0.0
        exchange_side = ""
        exchange_entry = 0.0
        exchange_upnl = 0.0

        if exchange_pos:
            exchange_qty = abs(float(exchange_pos.get("positionAmt", 0)))
            if exchange_qty > 0:
                exchange_side = "BUY" if float(exchange_pos.get("positionAmt", 0)) > 0 else "SELL"
                exchange_entry = float(exchange_pos.get("entryPrice", 0))
                exchange_upnl = float(exchange_pos.get("unRealizedProfit", 0))

        local_has_pos = self._position.is_open
        exchange_has_pos = exchange_qty > 0

        # ── 情况1: 本地有仓位, 交易所无仓位 → 断网期间被平仓 ──
        if local_has_pos and not exchange_has_pos:
            # 查询当前价格来计算最终PnL
            try:
                current_price = await self._client.get_ticker_price(sym)
            except Exception:
                current_price = self._position.entry_price

            # 计算最终PnL: 已实现(部分平仓) + 全部剩余仓位的未实现
            if self._position.side == "BUY":
                final_unrealized = (current_price - self._position.entry_price) * self._position.remaining_quantity
            else:
                final_unrealized = (self._position.entry_price - current_price) * self._position.remaining_quantity
            self._position.pnl_usd = self._position.realized_pnl + final_unrealized

            # 检查挂单来推断退出原因
            outcome = "sync_closed"
            try:
                open_orders = await self._client.get_open_orders(sym)
                has_sl = any(o.get("type") == "STOP_MARKET" for o in open_orders)
                has_tp = any(o.get("type") == "TAKE_PROFIT_MARKET" for o in open_orders)
                if has_sl and not has_tp:
                    outcome = "tp"  # SL单还在说明是TP触发的
                elif has_tp and not has_sl:
                    outcome = "sl"  # TP单还在说明是SL触发的
                elif not has_sl and not has_tp:
                    outcome = "sl_or_tp"  # 两个都没了, 可能都触发了
                # 清理剩余挂单
                if open_orders:
                    await self._client.cancel_all_orders(sym)
            except Exception as e:
                self._logger.error("[%s] SYNC: 查询挂单失败: %s", sym, e)

            self._logger.warning(
                "[%s] SYNC: 断网期间仓位已被平仓 (推断: %s) pnl=%.4f entry=%.4f",
                sym, outcome, self._position.pnl_usd, self._position.entry_price,
            )

            # 记录连胜连亏 + 进化引擎
            self._streak.record_outcome(sym, outcome)
            for strategy in self._strategies:
                if hasattr(strategy, "record_outcome"):
                    strategy.record_outcome(sym, self._position.pnl_usd > 0)

            # 重置本地状态
            self._position = AgentPosition()
            self._omega_history.clear()
            return

        # ── 情况2: 本地有仓位, 交易所也有, 但数量不一致 → 部分平仓已执行 ──
        if local_has_pos and exchange_has_pos:
            local_qty = self._position.remaining_quantity
            qty_diff = local_qty - exchange_qty

            if qty_diff > local_qty * 0.01:  # 差异超过1%认为有部分平仓
                # 交易所执行了部分平仓(例如Tier1的TP单在交易所触发)
                try:
                    current_price = await self._client.get_ticker_price(sym)
                except Exception:
                    current_price = self._position.entry_price

                # 计算已关闭部分的已实现PnL
                if self._position.side == "BUY":
                    partial_pnl = (current_price - self._position.entry_price) * qty_diff
                else:
                    partial_pnl = (self._position.entry_price - current_price) * qty_diff
                self._position.realized_pnl += partial_pnl
                self._position.remaining_quantity = exchange_qty

                # 标记Tier1已触发(如果减少了约30%)
                tier1_ratio = qty_diff / self._position.quantity
                if 0.2 < tier1_ratio < 0.4 and self._position.tp_tiers_hit and not self._position.tp_tiers_hit[0]:
                    self._position.tp_tiers_hit[0] = True
                    # 移动止损到入场价(保本)
                    self._position.stop_loss = self._position.entry_price
                    self._logger.info(
                        "[%s] SYNC: 检测到Tier1已在断网期间触发, SL移至入场价 %.4f",
                        sym, self._position.entry_price,
                    )

                self._logger.warning(
                    "[%s] SYNC: 仓位数量不一致 本地=%.6f 交易所=%.6f 差额=%.6f realized_pnl=%.4f",
                    sym, local_qty, exchange_qty, qty_diff, partial_pnl,
                )
            else:
                self._logger.info(
                    "[%s] SYNC: 仓位一致 qty=%.6f side=%s",
                    sym, exchange_qty, exchange_side,
                )

            # 确保交易所有止损单保护
            try:
                open_orders = await self._client.get_open_orders(sym)
                has_sl = any(o.get("type") == "STOP_MARKET" for o in open_orders)
                if not has_sl:
                    # 止损单丢失, 重新下单
                    sl_side = "SELL" if self._position.side == "BUY" else "BUY"
                    sl_order = await self._client.place_stop_market_order(
                        sym, sl_side, exchange_qty, self._position.stop_loss,
                    )
                    if sl_order.error:
                        self._logger.error("[%s] SYNC: 补下止损单失败: %s", sym, sl_order.error)
                    else:
                        self._logger.warning(
                            "[%s] SYNC: 止损单丢失, 已重新下单 sl=%.4f qty=%.6f",
                            sym, self._position.stop_loss, exchange_qty,
                        )
            except Exception as e:
                self._logger.error("[%s] SYNC: 检查/补下止损单失败: %s", sym, e)
            return

        # ── 情况3: 本地无仓位, 交易所有仓位 → 外部开仓或状态丢失 ──
        if not local_has_pos and exchange_has_pos:
            self._logger.warning(
                "[%s] SYNC: 交易所存在未知持仓 side=%s qty=%.6f entry=%.4f upnl=%.4f"
                " (可能是外部开仓或Agent重启后状态丢失)",
                sym, exchange_side, exchange_qty, exchange_entry, exchange_upnl,
            )
            # 不自动接管外部仓位, 只记录警告
            return

        # ── 情况4: 本地无仓位, 交易所无仓位 → 正常 ──
        self._logger.info("[%s] SYNC: 无持仓, 状态一致", sym)

    async def _gather_context(self) -> dict[str, Any]:
        """Gather additional market context for strategy evaluation."""
        sym = self._config.symbol
        context: dict[str, Any] = {}

        if self._config.dry_run:
            return context

        try:
            # Funding rate
            context["funding_rate"] = await self._client.get_funding_rate(sym)
        except Exception:
            pass

        try:
            # Long/short ratio
            context["ls_ratio"] = await self._client.get_long_short_ratio(sym)
        except Exception:
            pass

        try:
            # Open interest
            oi = await self._client.get_open_interest(sym)
            context["oi_change_pct"] = 0.0  # Would need historical to compute change
        except Exception:
            pass

        try:
            # Order book depth for liquidity gate
            book = await self._client.get_order_book(sym, limit=20)
            bids = book.get("bids", [])
            asks = book.get("asks", [])
            bid_notional = sum(float(b[0]) * float(b[1]) for b in bids[:10])
            ask_notional = sum(float(a[0]) * float(a[1]) for a in asks[:10])
            context["bid_notional_usd"] = bid_notional
            context["ask_notional_usd"] = ask_notional
            if bids and asks:
                mid = (float(bids[0][0]) + float(asks[0][0])) / 2
                spread = float(asks[0][0]) - float(bids[0][0])
                context["impact_fraction"] = spread / mid if mid > 0 else 0
        except Exception:
            pass

        return context

    def get_status(self) -> dict[str, Any]:
        """Get agent status for monitoring."""
        snap = self._physics.latest
        return {
            "symbol": self._config.symbol,
            "ready": self.is_ready,
            "bar_count": self._physics.bar_count,
            "position_open": self._position.is_open,
            "position_side": self._position.side,
            "position_pnl": self._position.pnl_usd,
            "last_signal": self._last_signal.signal_type.value if self._last_signal else "NONE",
            "omega": snap.omega if snap else 0.0,
            "price": snap.close if snap else 0.0,
            "dry_run": self._config.dry_run,
        }
