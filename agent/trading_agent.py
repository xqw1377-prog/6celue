"""
Independent Trading Agent: one per symbol.

Each agent:
- Maintains its own PhysicsEngine with rolling kline window
- Runs all 6 strategies on every signal
- Manages its own position state and streak cooldown
- Places orders independently via the shared Binance client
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
)
from exchange.binance_client import BinanceClient, BinanceClientError, OrderResult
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
    kline_interval: str = "3m"
    history_klines_limit: int = 500
    allow_new_entries: bool = True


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
    pnl_usd: float = 0.0
    has_partial_profit: bool = False  # True after Tier 1 partial close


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
    def leverage(self) -> int:
        return self._config.leverage

    @property
    def is_ready(self) -> bool:
        """Agent has enough bars to start trading."""
        return self._physics.bar_count >= self._config.min_bars_before_trading

    def set_allow_new_entries(self, allowed: bool) -> None:
        self._config.allow_new_entries = allowed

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
            klines = await self._client.get_klines(
                sym,
                interval=self._config.kline_interval,
                limit=self._config.history_klines_limit,
            )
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
        Process a new kline bar from WebSocket.

        This is the main entry point called on every 3-minute bar.
        """
        if symbol.upper() != self._config.symbol:
            return

        # Only feed closed bars into the physics rolling window;
        # for intermediate ticks, just update the latest snapshot's price
        # for position monitoring without corrupting the bar history.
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
            await self._monitor_position(snapshot, is_closed_bar=False)
            return

        if not self.is_ready:
            return

        # Compute signal from physics
        signal = compute_signal(snapshot)
        self._last_signal = signal

        # If we have an open position, monitor it
        if self._position.is_open:
            await self._monitor_position(snapshot, is_closed_bar=True)
            return

        # No position: evaluate for new entry
        if signal.is_actionable:
            if not self._config.allow_new_entries:
                return
            await self._evaluate_and_execute(signal, snapshot)

    async def _evaluate_and_execute(
        self, signal: SignalResult, snapshot: PhysicsSnapshot
    ) -> None:
        """Run the signal through all 6 strategies and execute if all pass."""
        sym = self._config.symbol

        # Check streak cooldown first
        can_enter, cooldown_reason = self._streak.can_enter(sym)
        if not can_enter:
            self._logger.info("[%s] Blocked by cooldown: %s", sym, cooldown_reason)
            return

        # Collect market context for strategies
        context = await self._gather_context()

        # Run all strategies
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
                    "[%s] REJECTED by %s: %s",
                    sym, verdict.strategy_name, verdict.reason,
                )
                rejected = True
                break

            # Accumulate adjustments
            position_multiplier *= verdict.position_multiplier
            if verdict.adjusted_stop_loss is not None:
                adjusted_stop_loss = verdict.adjusted_stop_loss
            if verdict.take_profit_targets:
                take_profit_targets = verdict.take_profit_targets

        if rejected:
            return

        # All strategies passed - execute trade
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
        """Execute a trade entry."""
        sym = self._config.symbol

        # Compute position size
        # Use per-coin allocated balance if set by fund allocator,
        # otherwise fall back to full account balance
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
            balance = 10000.0 / 6  # Dry-run: equal split across 6 coins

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
            self._logger.info(
                "[%s] Order filled: id=%d status=%s avg_price=%s",
                sym, order.order_id, order.status, order.avg_price,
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
                tp_qty = pos_result.quantity * (0.3 if i == 0 else 0.7)
                tp_order = await self._client.place_take_profit_market_order(
                    sym, tp_side, tp_qty, tp_price
                )
                if tp_order.error:
                    self._logger.error(
                        "[%s] TP order %d failed: %s", sym, i + 1, tp_order.error
                    )

        # Update position state
        self._position = AgentPosition(
            is_open=True,
            side=order_side,
            entry_price=signal.entry_price,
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
        """Detect sudden Omega collapse during open position."""
        if len(self._omega_history) < OMEGA_COLLAPSE_WINDOW_MIN:
            return False
        recent = self._omega_history[-OMEGA_COLLAPSE_WINDOW_MIN:]
        if len(recent) < 2:
            return False
        peak = max(recent[:-1])
        current = recent[-1]
        return peak >= OMEGA_VACUUM_THRESHOLD and current <= OMEGA_COLLAPSE_THRESHOLD

    async def _partial_close(self, quantity: float, reason: str) -> bool:
        """Close a partial amount of the current position.

        Uses reduceOnly to prevent accidentally opening a reverse position
        if the exchange-side TP order already filled.

        Returns True if the partial close succeeded (or dry_run), False on failure.
        """
        sym = self._config.symbol
        if not self._config.dry_run:
            close_side = "SELL" if self._position.side == "BUY" else "BUY"
            params = {
                "symbol": sym,
                "side": close_side.upper(),
                "type": "MARKET",
                "quantity": f"{quantity:.8f}".rstrip("0").rstrip("."),
                "reduceOnly": "true",
            }
            try:
                resp = await self._client._request("POST", "/fapi/v1/order", params=params, signed=True)
                order = self._client._parse_order_result(resp)
                if order.error:
                    self._logger.error("[%s] Partial close failed: %s", sym, order.error)
                    return False
            except BinanceClientError as e:
                self._logger.error("[%s] Partial close request failed: %s", sym, e)
                return False
        self._position.remaining_quantity -= quantity
        self._logger.info(
            "[%s] PARTIAL CLOSE (%.0f%%): qty=%.6f remaining=%.6f reason=%s",
            sym, (quantity / self._position.quantity) * 100,
            quantity, self._position.remaining_quantity, reason,
        )
        return True

    async def _monitor_position(self, snapshot: PhysicsSnapshot, is_closed_bar: bool = False) -> None:
        """Monitor an open position for exit conditions."""
        if not self._position.is_open:
            return

        sym = self._config.symbol
        current_price = snapshot.close

        # Only track omega from closed bars to avoid flooding with stale values
        # from intermediate WebSocket ticks
        if is_closed_bar:
            self._omega_history.append(snapshot.omega)
            if len(self._omega_history) > 20:
                self._omega_history = self._omega_history[-20:]

        # --- Omega collapse emergency exit ---
        if self._detect_omega_collapse():
            self._logger.info(
                "[%s] OMEGA COLLAPSE detected: emergency exit (omega=%.4f)",
                sym, snapshot.omega,
            )
            await self._close_position("omega_collapse")
            return

        # --- Stop-loss check ---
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

        # --- Tiered take-profit check ---
        for i, tp in enumerate(self._position.take_profit_targets):
            if i >= len(self._position.tp_tiers_hit) or self._position.tp_tiers_hit[i]:
                continue  # Already triggered or invalid

            tp_hit = False
            if self._position.side == "BUY" and current_price >= tp:
                tp_hit = True
            elif self._position.side == "SELL" and current_price <= tp:
                tp_hit = True

            if tp_hit:
                self._position.tp_tiers_hit[i] = True
                if i == 0:
                    # Tier 1: reduce 30%, move SL to entry (breakeven)
                    # Cancel exchange-side TP/SL orders FIRST to prevent
                    # race condition where both exchange TP and agent try
                    # to close the same 30%.
                    reduce_qty = self._position.quantity * 0.30
                    if reduce_qty > 0 and self._position.remaining_quantity > reduce_qty:
                        self._logger.info(
                            "[%s] TIER 1 HIT at %.4f: reducing 30%%, SL -> entry",
                            sym, current_price,
                        )
                        # 1) Cancel ALL exchange orders first (TP + SL)
                        if not self._config.dry_run:
                            try:
                                await self._client.cancel_all_orders(sym)
                            except Exception as e:
                                self._logger.error("[%s] Failed to cancel orders: %s", sym, e)
                        # 2) Partial close with reduceOnly to avoid reverse position
                        closed_ok = await self._partial_close(reduce_qty, "tier1_reduce_30pct")
                        if closed_ok:
                            self._position.has_partial_profit = True
                        if not closed_ok:
                            # Partial close failed — un-mark tier so it can retry next bar.
                            # Re-place original SL/TP since we already cancelled them.
                            self._position.tp_tiers_hit[i] = False
                            self._logger.warning(
                                "[%s] Tier 1 partial close failed, reverting tier hit flag", sym,
                            )
                            if not self._config.dry_run:
                                try:
                                    sl_side = "SELL" if self._position.side == "BUY" else "BUY"
                                    await self._client.place_stop_market_order(
                                        sym, sl_side, self._position.remaining_quantity,
                                        self._position.stop_loss,
                                    )
                                    for j, tp_price in enumerate(self._position.take_profit_targets):
                                        if j < len(self._position.tp_tiers_hit) and self._position.tp_tiers_hit[j]:
                                            continue
                                        # Restore original 30%/70% split quantities
                                        tp_qty = self._position.quantity * (0.3 if j == 0 else 0.7)
                                        await self._client.place_take_profit_market_order(
                                            sym, sl_side, tp_qty, tp_price,
                                        )
                                except Exception as e:
                                    self._logger.error("[%s] Failed to restore SL/TP: %s", sym, e)
                            break
                        # 3) Move stop-loss to entry price (breakeven)
                        self._position.stop_loss = self._position.entry_price
                        # 4) Place new SL order for remaining quantity
                        # 5) Re-place TP2 order so position has exchange-side protection
                        if not self._config.dry_run:
                            try:
                                sl_side = "SELL" if self._position.side == "BUY" else "BUY"
                                await self._client.place_stop_market_order(
                                    sym, sl_side, self._position.remaining_quantity,
                                    self._position.entry_price,
                                )
                                # Re-place remaining TP orders that haven't been hit
                                for j, tp_price in enumerate(self._position.take_profit_targets):
                                    if j <= i:
                                        continue  # Skip already-hit tiers
                                    if j < len(self._position.tp_tiers_hit) and self._position.tp_tiers_hit[j]:
                                        continue
                                    tp_order = await self._client.place_take_profit_market_order(
                                        sym, sl_side, self._position.remaining_quantity, tp_price,
                                    )
                                    if tp_order.error:
                                        self._logger.error(
                                            "[%s] TP%d re-place failed: %s", sym, j + 1, tp_order.error
                                        )
                            except Exception as e:
                                self._logger.error("[%s] Failed to place new SL/TP: %s", sym, e)
                else:
                    # Tier 2+: close all remaining
                    self._logger.info(
                        "[%s] TIER %d HIT at %.4f: closing all remaining",
                        sym, i + 1, current_price,
                    )
                    await self._close_position("tp")
                    return

        # Compute unrealized PnL
        if self._position.side == "BUY":
            self._position.pnl_usd = (current_price - self._position.entry_price) * self._position.remaining_quantity
        else:
            self._position.pnl_usd = (self._position.entry_price - current_price) * self._position.remaining_quantity

    async def _close_position(self, outcome: str) -> None:
        """Close the current position and record outcome."""
        sym = self._config.symbol

        if not self._config.dry_run:
            try:
                await self._client.cancel_all_orders(sym)
                result = await self._client.close_position(sym)
                if result and result.error:
                    self._logger.error("[%s] Close position failed: %s", sym, result.error)
            except Exception as e:
                self._logger.error("[%s] Error closing position: %s", sym, e)

        self._logger.info(
            "[%s] POSITION CLOSED: outcome=%s pnl=%.4f entry=%.4f id=%s",
            sym, outcome, self._position.pnl_usd,
            self._position.entry_price, self._position.signal_id,
        )

        # Record outcome for streak tracking.
        # A breakeven SL after Tier 1 partial profit is net-profitable;
        # don't count it as a streak loss that triggers cooldown.
        streak_outcome = outcome
        if outcome == "sl" and self._position.has_partial_profit:
            streak_outcome = "breakeven"
        self._streak.record_outcome(sym, streak_outcome)

        # Record for evolution engine
        for strategy in self._strategies:
            if hasattr(strategy, "record_outcome"):
                strategy.record_outcome(sym, streak_outcome in ("tp", "breakeven"))

        # Reset position and omega history
        self._position = AgentPosition()
        self._omega_history.clear()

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
