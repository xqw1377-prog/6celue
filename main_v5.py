#!/usr/bin/env python3
"""
V5 Trading System - Full V5LiveTrader Integration

Runs 6 independent trading agents (one per symbol), each using
the complete V5LiveTrader logic from config/strategies/.

This system 100% uses V5LiveTrader for:
- Signal generation (Ω/κ physics)
- Entry timing and pricing (with confirm_bars)
- Exit management (ATR stop, trailing stop, max RR, timeout, max_hold)
- Position sizing

Usage:
    # Dry run (default, no real orders):
    python main_v5.py

    # Live trading:
    python main_v5.py --live

    # Custom symbols:
    python main_v5.py --symbols BTCUSDT ETHUSDT SOLUSDT

    # With testnet:
    python main_v5.py --testnet
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
import signal
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional

from dotenv import load_dotenv

DEFAULT_LEVERAGE = 30
HEARTBEAT_INTERVAL_S = 5
from dashboard.state import AccountBalance, AgentSnapshot, EventState, FundAllocation, SignalRecord, StateWriter, TradeRecord, read_event_state
from engine.trader import V4LiveTrader, Bar, EventType, TradeEvent
from engine.risk_manager import RiskManager, PositionRisk
from exchange.binance_client import BinanceClient
from exchange.binance_ws import MultiStreamManager
from utils.logger import setup_logging

logger = logging.getLogger(__name__)

# Default 10 symbols
DEFAULT_SYMBOLS = [
    "BTCUSDT",
    "ETHUSDT",
    "SOLUSDT",
    "BNBUSDT",
    "XRPUSDT",
    "DOGEUSDT",
    "ADAUSDT",
    "DOTUSDT",
    "LINKUSDT",
    "LTCUSDT",
    "TAOUSDT",
    "AAVEUSDT",
]

ROOT = Path(__file__).resolve().parent
STREAK_STATE_PATH = ROOT / "data" / "streak_state.json"
EVENT_ACTIONABLE_MODES = {"PANIC_EXIT", "FORCE_LONG", "FORCE_SHORT"}
EVENT_ENTRY_NOTIONAL_USD = 5.0
EVENT_ENTRY_MAX_SYMBOLS = 2
EVENT_STOP_BUFFER_PCT = 0.012
AUTO_EVENT_MIN_CONFIDENCE = 0.70
AUTO_EVENT_READY_STREAK = 2
AUTO_EVENT_COOLDOWN_SECONDS = 1800


def _load_streak_state() -> dict[str, Any]:
    if STREAK_STATE_PATH.exists():
        try:
            with open(STREAK_STATE_PATH) as f:
                data = json.load(f)
            if isinstance(data, dict) and isinstance(data.get("symbols"), dict):
                return data
        except (json.JSONDecodeError, OSError):
            pass
    return {"updated_at": "", "symbols": {}}


def _save_streak_state(state: dict[str, Any]) -> None:
    STREAK_STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    state["updated_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
    tmp = STREAK_STATE_PATH.with_suffix(".json.tmp")
    with open(tmp, "w") as f:
        json.dump(state, f)
    os.replace(tmp, STREAK_STATE_PATH)


def _get_symbol_streak(symbol: str) -> dict[str, Any]:
    state = _load_streak_state()
    return state["symbols"].get(symbol, {
        "consecutive_sl": 0,
        "cooldown_until_ts": 0.0,
        "last_outcome": "",
        "last_outcome_ts": 0.0,
    })


def _record_symbol_outcome(symbol: str, outcome: str, cooldown_seconds: float = 0.0) -> dict[str, Any]:
    state = _load_streak_state()
    symbols = state.setdefault("symbols", {})
    current = symbols.get(symbol, {
        "consecutive_sl": 0,
        "cooldown_until_ts": 0.0,
        "last_outcome": "",
        "last_outcome_ts": 0.0,
    })
    now_ts = time.time()
    if outcome == "sl":
        current["consecutive_sl"] = int(current.get("consecutive_sl", 0) or 0) + 1
        current["cooldown_until_ts"] = now_ts + max(cooldown_seconds, 0.0)
    else:
        current["consecutive_sl"] = 0
        current["cooldown_until_ts"] = 0.0
    current["last_outcome"] = outcome
    current["last_outcome_ts"] = now_ts
    symbols[symbol] = current
    _save_streak_state(state)
    return current


async def _backfill_trade_history_from_exchange(
    state_writer: StateWriter,
    client: BinanceClient,
    symbols: list[str],
) -> int:
    """Backfill missing completed trades from recent Binance user trade history."""
    existing_ids = {t.signal_id for t in state_writer._state.trades}
    added = 0

    for symbol in symbols:
        try:
            user_trades = await client.get_user_trades(symbol, limit=50)
        except Exception as e:
            logger.warning("[%s] Trade history backfill failed: %s", symbol, e)
            continue

        for trade in user_trades:
            realized_pnl = float(trade.get("realizedPnl", 0) or 0)
            if abs(realized_pnl) <= 1e-12:
                continue

            order_id = int(trade.get("orderId", 0) or 0)
            trade_time_ms = int(trade.get("time", 0) or 0)
            signal_id = f"hist_{symbol}_{order_id}_{trade_time_ms}"
            if signal_id in existing_ids:
                continue

            qty = float(trade.get("qty", 0) or 0)
            price = float(trade.get("price", 0) or 0)
            buyer = bool(trade.get("buyer", False))
            side = str(trade.get("side", "") or ("BUY" if buyer else "SELL"))
            closed_at = trade_time_ms / 1000 if trade_time_ms > 0 else time.time()
            outcome = "tp" if realized_pnl > 0 else "sl"

            hist_trade = TradeRecord(
                signal_id=signal_id,
                symbol=symbol,
                side=side,
                entry_price=price,
                exit_price=price,
                quantity=qty,
                pnl_usd=realized_pnl,
                outcome=outcome,
                opened_at=max(closed_at - 60.0, 0.0),
                closed_at=closed_at,
                omega_at_entry=0.0,
                signal_type="V5_HIST_SYNC",
            )
            state_writer.record_trade(hist_trade)
            existing_ids.add(signal_id)
            added += 1

    return added


@dataclass
class V5AgentState:
    """State for a single V5 trading agent."""
    symbol: str
    trader: V4LiveTrader
    position_open: bool = False
    entry_price: float = 0.0
    unrealized_pnl: float = 0.0
    last_price: float = 0.0
    prev_price: float = 0.0  # Previous price for calculating change
    price_change_percent: float = 0.0  # Price change percentage
    last_events: list[dict] = None

    def __post_init__(self):
        if self.last_events is None:
            self.last_events = []


class V5TradingAgent:
    """V5 trading agent for a single symbol."""

    def __init__(
        self,
        symbol: str,
        trader: V4LiveTrader,
        binance_client: BinanceClient,
        dry_run: bool = True,
        leverage: int = 30,
        max_notional_usd: float = 10.0,
        state_writer: Optional[StateWriter] = None,
        risk_manager: Optional[RiskManager] = None,
    ) -> None:
        self.symbol = symbol
        self.trader = trader
        self.client = binance_client
        self.dry_run = dry_run
        self.leverage = leverage
        self.max_notional_usd = max_notional_usd
        self.state_writer = state_writer
        self.risk_manager = risk_manager
        self.state = V5AgentState(
            symbol=symbol,
            trader=trader,
        )
        self._logger = logging.getLogger(f"v5agent.{symbol}")
        self._historical_loaded = False
        self.event_mode = "NORMAL"

    async def _record_sync_trade(self, outcome: str, local_position: dict[str, Any], exit_price: float) -> None:
        """Record a synthetic trade when reconnect sync infers an offline exit."""
        if not self.state_writer:
            return
        from dashboard.state import TradeRecord

        side = str(local_position.get("side", "") or "").upper()
        entry_price = float(local_position.get("entry_price", self.state.entry_price) or self.state.entry_price or 0.0)
        quantity = float(local_position.get("entry_qty", 0.0) or 0.0)
        pnl_usd = 0.0
        closed_at = time.time()
        opened_at = max(closed_at - 60.0, 0.0)
        signal_suffix = int(closed_at)
        signal_type = "V5_SYNC_PRICE_FALLBACK"

        expected_close_side = ""
        if side == "LONG":
            expected_close_side = "SELL"
        elif side == "SHORT":
            expected_close_side = "BUY"

        def _trade_score(trade_item: dict[str, Any]) -> tuple[int, float, float]:
            trade_side = str(trade_item.get("side", "") or "").upper()
            realized_pnl = float(trade_item.get("realizedPnl", 0) or 0.0)
            trade_qty = abs(float(trade_item.get("qty", 0) or 0.0))
            trade_price = float(trade_item.get("price", 0) or 0.0)
            side_match = 1 if expected_close_side and trade_side == expected_close_side else 0
            pnl_match = 1 if ((outcome == "tp" and realized_pnl > 0) or (outcome == "sl" and realized_pnl < 0)) else 0
            qty_penalty = abs(trade_qty - quantity) if quantity > 0 else 0.0
            price_penalty = abs(trade_price - exit_price) if exit_price > 0 and trade_price > 0 else 0.0
            return (side_match + pnl_match, -qty_penalty, -price_penalty)

        def _order_score(order_item: dict[str, Any]) -> tuple[int, float]:
            order_side = str(order_item.get("side", "") or "").upper()
            executed_qty = abs(float(order_item.get("executedQty", 0) or 0.0))
            side_match = 1 if expected_close_side and order_side == expected_close_side else 0
            qty_penalty = abs(executed_qty - quantity) if quantity > 0 else 0.0
            return (side_match, -qty_penalty)

        try:
            recent_trades = await self.client.get_user_trades(self.symbol, limit=20)
            candidate_trades = [
                t for t in recent_trades
                if abs(float(t.get("realizedPnl", 0) or 0.0)) > 1e-12
            ]
            if candidate_trades:
                best_trade = max(candidate_trades, key=lambda t: (_trade_score(t), int(t.get("time", 0) or 0)))
                realized_pnl = float(best_trade.get("realizedPnl", 0) or 0.0)
                trade_price = float(best_trade.get("price", 0) or 0.0)
                trade_qty = abs(float(best_trade.get("qty", 0) or 0.0))
                trade_time_ms = int(best_trade.get("time", 0) or 0)
                trade_side = str(best_trade.get("side", "") or "").upper()
                if trade_side in {"BUY", "SELL"}:
                    side = trade_side
                elif bool(best_trade.get("buyer", False)):
                    side = "BUY"
                elif best_trade.get("buyer") is not None:
                    side = "SELL"
                if trade_price > 0:
                    exit_price = trade_price
                if trade_qty > 0:
                    quantity = trade_qty
                pnl_usd = realized_pnl
                if trade_time_ms > 0:
                    closed_at = trade_time_ms / 1000.0
                    signal_suffix = trade_time_ms
                order_id = int(best_trade.get("orderId", 0) or 0)
                if order_id > 0:
                    signal_suffix = order_id if trade_time_ms <= 0 else int(f"{order_id}{trade_time_ms}")
                signal_type = "V5_SYNC_TRADE_MATCH"

            recent_orders = await self.client.get_all_orders(self.symbol, limit=20)
            filled_orders = [
                o for o in recent_orders
                if str(o.get("status", "")).upper() == "FILLED"
            ]
            if filled_orders and signal_type == "V5_SYNC_PRICE_FALLBACK":
                best_order = max(filled_orders, key=lambda o: (_order_score(o), int(o.get("updateTime", 0) or 0)))
                avg_price = float(best_order.get("avgPrice", 0) or 0.0)
                executed_qty = abs(float(best_order.get("executedQty", 0) or 0.0))
                update_time_ms = int(best_order.get("updateTime", 0) or 0)
                order_side = str(best_order.get("side", "") or "").upper()
                if avg_price > 0 and entry_price <= 0:
                    entry_price = avg_price
                if executed_qty > 0 and quantity <= 0:
                    quantity = executed_qty
                if order_side in {"BUY", "SELL"} and side not in {"BUY", "SELL"}:
                    side = order_side
                if update_time_ms > 0:
                    closed_at = update_time_ms / 1000.0
                    order_id = int(best_order.get("orderId", 0) or 0)
                    signal_suffix = order_id if order_id > 0 else update_time_ms
                signal_type = "V5_SYNC_ORDER_MATCH"
        except Exception as e:
            self._logger.warning("[%s] Failed to enrich sync trade from exchange history: %s", self.symbol, e)

        if side == "LONG":
            side = "BUY"
        elif side == "SHORT":
            side = "SELL"

        if entry_price <= 0:
            entry_price = float(local_position.get("entry_price", 0.0) or self.state.entry_price or 0.0)
        if quantity <= 0:
            quantity = float(local_position.get("entry_qty", 0.0) or 0.0)
        if opened_at <= 0:
            opened_at = max(closed_at - 60.0, 0.0)

        if pnl_usd == 0.0 and entry_price > 0 and exit_price > 0 and quantity > 0:
            if side == "BUY":
                pnl_usd = (exit_price - entry_price) * quantity
            elif side == "SELL":
                pnl_usd = (entry_price - exit_price) * quantity

        if outcome == "tp" and pnl_usd < 0:
            pnl_usd = abs(pnl_usd)
        elif outcome == "sl" and pnl_usd > 0:
            pnl_usd = -abs(pnl_usd)

        trade = TradeRecord(
            signal_id=f"sync_{self.symbol}_{signal_suffix}",
            symbol=self.symbol,
            side=side,
            entry_price=entry_price,
            exit_price=exit_price,
            quantity=quantity,
            pnl_usd=pnl_usd,
            outcome=outcome,
            opened_at=opened_at,
            closed_at=closed_at,
            omega_at_entry=0.0,
            signal_type=signal_type,
        )
        self.state_writer.record_trade(trade)
        self.state_writer.flush()

    async def _infer_sync_outcome(
        self,
        local_position: dict[str, Any],
        last_price: float,
    ) -> tuple[str, float]:
        """Infer offline close outcome using recent Binance order/trade history first, then price fallback."""
        try:
            recent_orders = await self.client.get_all_orders(self.symbol, limit=20)
            filled_algo_orders = [
                o for o in recent_orders
                if str(o.get("status", "")).upper() == "FILLED"
                and str(o.get("type", "")).upper() in {"STOP_MARKET", "TAKE_PROFIT_MARKET"}
            ]
            if filled_algo_orders:
                latest = max(filled_algo_orders, key=lambda o: int(o.get("updateTime", 0) or 0))
                order_type = str(latest.get("type", "")).upper()
                avg_price = float(latest.get("avgPrice", 0) or 0)
                stop_price = float(latest.get("stopPrice", 0) or 0)
                exit_price = avg_price if avg_price > 0 else stop_price if stop_price > 0 else last_price
                outcome = "tp" if order_type == "TAKE_PROFIT_MARKET" else "sl"
                return outcome, exit_price

            recent_trades = await self.client.get_user_trades(self.symbol, limit=20)
            if recent_trades:
                latest_trade = max(recent_trades, key=lambda t: int(t.get("time", 0) or 0))
                realized_pnl = float(latest_trade.get("realizedPnl", 0) or 0)
                exit_price = float(latest_trade.get("price", 0) or 0) or last_price
                if realized_pnl > 0:
                    return "tp", exit_price
                if realized_pnl < 0:
                    return "sl", exit_price
        except Exception as e:
            self._logger.warning("[%s] Failed to infer sync outcome from history: %s", self.symbol, e)

        stop_loss = float(local_position.get("stop_loss", 0.0) or 0.0)
        local_side = str(local_position.get("side", "NONE") or "NONE").upper()
        if local_side == "LONG" and stop_loss > 0 and last_price > 0:
            return ("sl", last_price) if last_price <= stop_loss else ("tp", last_price)
        if local_side == "SHORT" and stop_loss > 0 and last_price > 0:
            return ("sl", last_price) if last_price >= stop_loss else ("tp", last_price)
        return "sl", last_price

    async def sync_position_from_exchange(self) -> None:
        """Reconcile local trader state with exchange after reconnect."""
        if self.dry_run:
            return

        try:
            local_status = self.get_status()
            local_open = bool(local_status.get("position_open"))
            trader_state = local_status.get("v5_state", {})
            local_position = trader_state.get("position") or {}
            cooldown_seconds = float(getattr(self.trader, "cooldown", 0) or 0) * 180.0

            exchange_pos = await self.client.get_position(self.symbol)
            open_orders = await self.client.get_open_orders(self.symbol)
            open_algo_orders = await self.client.get_open_algo_orders(self.symbol)
            protective_orders = [
                o for o in open_orders
                if str(o.get("type", "")).upper() in {"STOP_MARKET", "TAKE_PROFIT_MARKET"}
            ]
            protective_orders.extend(
                o for o in open_algo_orders
                if str(o.get("orderType", "")).upper() in {"STOP_MARKET", "TAKE_PROFIT_MARKET"}
            )

            if local_open and not exchange_pos:
                last_price = float(self.state.last_price or 0.0)
                outcome, exit_price = await self._infer_sync_outcome(local_position, last_price)
                self._logger.warning(
                    "[%s] Reconnect sync: local position exists but exchange is flat. Assuming position already closed by %s.",
                    self.symbol,
                    outcome.upper(),
                )
                await self._record_sync_trade(outcome, local_position, exit_price)
                self.trader.force_flatten()
                self.state.position_open = False
                self.state.unrealized_pnl = 0.0
                _record_symbol_outcome(self.symbol, outcome, cooldown_seconds)
                if self.risk_manager:
                    self.risk_manager.remove_position(self.symbol)
                return

            if local_open and exchange_pos:
                amt = float(exchange_pos.get("positionAmt", 0) or 0)
                exchange_qty = abs(amt)
                position_side = str(exchange_pos.get("positionSide", "BOTH") or "BOTH").upper()
                local_qty = float(local_position.get("entry_qty", 0.0) or 0.0)
                if local_qty > 0 and exchange_qty + 1e-8 < local_qty:
                    self._logger.warning(
                        "[%s] Reconnect sync: partial reduce detected local_qty=%.8f exchange_qty=%.8f",
                        self.symbol,
                        local_qty,
                        exchange_qty,
                    )
                    self.state.position_open = exchange_qty > 0
                    self.state.entry_price = float(exchange_pos.get("entryPrice", self.state.entry_price) or self.state.entry_price)
                    self.state.unrealized_pnl = float(exchange_pos.get("unRealizedProfit", 0) or 0.0)

                has_stop = any(str(o.get("type", "")).upper() == "STOP_MARKET" for o in protective_orders)
                if not has_stop:
                    stop_loss = float(local_position.get("stop_loss", 0.0) or 0.0)
                    if stop_loss > 0 and exchange_qty > 0:
                        sl_side = "SELL" if position_side == "LONG" else "BUY"
                        sl_order = await self.client.place_stop_market_order(
                            symbol=self.symbol,
                            side=sl_side,
                            quantity=exchange_qty,
                            stop_price=stop_loss,
                            position_side=position_side,
                        )
                        if sl_order.error:
                            self._logger.error(
                                "[%s] Reconnect sync: failed to restore stop-loss order: %s",
                                self.symbol,
                                sl_order.error,
                            )
                        else:
                            self._logger.warning(
                                "[%s] Reconnect sync: restored missing STOP_MARKET order id=%s qty=%.8f stop=%.8f",
                                self.symbol,
                                sl_order.order_id,
                                exchange_qty,
                                stop_loss,
                            )

                self.state.position_open = exchange_qty > 0
                self.state.entry_price = float(exchange_pos.get("entryPrice", self.state.entry_price) or self.state.entry_price)
                self.state.unrealized_pnl = float(exchange_pos.get("unRealizedProfit", 0) or 0.0)
                return

            if (not local_open) and exchange_pos:
                amt = float(exchange_pos.get("positionAmt", 0) or 0)
                self._logger.warning(
                    "[%s] Reconnect sync: exchange still has position %.8f but local strategy is flat; not auto-taking over.",
                    self.symbol,
                    amt,
                )
                self.state.unrealized_pnl = float(exchange_pos.get("unRealizedProfit", 0) or 0.0)
                return

            self.state.position_open = False
            self.state.unrealized_pnl = 0.0
        except Exception as e:
            self._logger.error("[%s] sync_position_from_exchange failed: %s", self.symbol, e)

    async def initialize(self, historical_klines: list[dict]) -> None:
        """Initialize by feeding historical klines into V4LiveTrader."""
        self._logger.info("[%s] Initializing V5 agent", self.symbol)

        if historical_klines:
            last_bar = self._kline_to_bar(historical_klines[-1])
            self.state.last_price = last_bar.close
            self.state.prev_price = last_bar.close

        # Feed historical klines
        for kline in historical_klines:
            bar = self._kline_to_bar(kline)
            self.trader.on_bar(bar)

        self._historical_loaded = True
        self._logger.info(
            "[%s] Initialized with %d historical bars, ready=%s",
            self.symbol,
            len(historical_klines),
            self.trader.bar_count > 0,
        )

    @property
    def is_ready(self) -> bool:
        return self._historical_loaded

    def _kline_to_bar(self, kline: dict) -> Bar:
        """Convert Binance kline dict to V4 Bar."""
        return Bar(
            timestamp=str(kline.get("timestamp", kline.get("t", 0))),
            open=float(kline.get("open", kline.get("o", 0))),
            high=float(kline.get("high", kline.get("h", 0))),
            low=float(kline.get("low", kline.get("l", 0))),
            close=float(kline.get("close", kline.get("c", 0))),
            volume=float(kline.get("volume", kline.get("v", 0))),
        )

    async def on_kline(self, symbol: str, kline: dict) -> None:
        """Process a new kline bar from WebSocket."""
        if symbol.upper() != self.symbol:
            return

        is_closed = kline.get("is_closed", False)
        if not is_closed:
            # Just update price for monitoring
            new_price = float(kline.get("close", kline.get("c", 0)))
            # Calculate price change from previous close to current price
            if self.state.prev_price > 0:
                self.state.price_change_percent = ((new_price - self.state.prev_price) / self.state.prev_price) * 100
                self._logger.debug("[%s] Price updated: %.2f -> %.2f (change: %.2f%%)", self.symbol, self.state.prev_price, new_price, self.state.price_change_percent)
            else:
                self._logger.debug("[%s] Initial price set: %.2f", self.symbol, new_price)
            self.state.last_price = new_price
            return

        # Process closed bar through V4LiveTrader (V5 logic)
        bar = self._kline_to_bar(kline)
        # Calculate price change from previous close to current close
        if self.state.prev_price > 0:
            self.state.price_change_percent = ((bar.close - self.state.prev_price) / self.state.prev_price) * 100
            self._logger.debug("[%s] Closed bar price updated: %.2f -> %.2f (change: %.2f%%)", self.symbol, self.state.prev_price, bar.close, self.state.price_change_percent)
        else:
            self._logger.debug("[%s] Initial closed bar price set: %.2f", self.symbol, bar.close)
        # Update previous price for next calculation
        self.state.prev_price = bar.close
        self.state.last_price = bar.close
        events = self.trader.on_bar(bar)
        self.state.last_events = [evt.to_dict() for evt in events]
        self.state.position_open = self.trader.has_position

        # Check for rejected signals by examining trader's current state
        if self.state_writer:
            from dashboard.state import SignalRecord
            # Check if there was a signal check that resulted in rejection
            # We can infer this from the trader's current indicators
            omega = getattr(self.trader, "_cur_omega", 0.0)
            vol_ratio = getattr(self.trader, "_cur_vol_ratio", 0.0)
            is_event = getattr(self.trader, "_cur_is_event", False)
            bar_idx = getattr(self.trader, "_bar_idx", 0)
            last_exit_bar = getattr(self.trader, "_last_exit_bar", -999999)
            cooldown = getattr(self.trader, "cooldown", 0)
            
            # Check if we're in cooldown
            if bar_idx <= last_exit_bar + cooldown:
                signal = SignalRecord(
                    timestamp=time.time(),
                    symbol=self.symbol,
                    signal_type="V5",
                    side="",
                    omega=omega,
                    entry_price=bar.close,
                    action="cooldown",
                    reject_reason=f"Cooldown period active ({bar_idx} <= {last_exit_bar + cooldown})"
                )
                self.state_writer.record_signal(signal)
                self.state_writer.flush()
            # Check if there's a pending signal (confirm_bars > 0)
            pending_signal_bar = getattr(self.trader, "_pending_signal_bar", -1)
            pending_signal_side = getattr(self.trader, "_pending_signal_side", None)
            if pending_signal_bar >= 0 and pending_signal_side:
                signal = SignalRecord(
                    timestamp=time.time(),
                    symbol=self.symbol,
                    signal_type="V5",
                    side=pending_signal_side.value,
                    omega=omega,
                    entry_price=bar.close,
                    action="pending",
                    reject_reason=f"Waiting for {getattr(self.trader, 'confirm_bars', 0)} confirm bars"
                )
                self.state_writer.record_signal(signal)
                self.state_writer.flush()

        # Process events
        for evt in events:
            await self._process_event(evt)

    async def _process_event(self, evt: TradeEvent) -> None:
        """Process a single V5 trade event."""
        self._logger.info(
            "[%s] V5 Event: %s",
            self.symbol,
            json.dumps(evt.to_dict(), indent=2, default=str),
        )

        if evt.event in (EventType.OPEN_LONG, EventType.OPEN_SHORT):
            await self._handle_open(evt)
        elif evt.event in (
            EventType.CLOSE_STOP,
            EventType.CLOSE_TRAIL,
            EventType.CLOSE_MAX_RR,
            EventType.CLOSE_TIMEOUT,
        ):
            await self._handle_close(evt)
        elif evt.event == EventType.TRAIL_UPDATE:
            self._logger.info(
                "[%s] Trailing stop updated: new_stop=%.8f best_r=%.2f",
                self.symbol,
                evt.new_trail_stop,
                evt.best_r,
            )
            # Update trailing stop on exchange
            if not self.dry_run and self.state.position_open:
                try:
                    # Cancel existing stop orders
                    await self.client.cancel_all_orders(self.symbol)
                    # Place new stop order with updated stop price
                    sl_side = "SELL" if evt.side.value == "LONG" else "BUY"
                    position_side = evt.side.value
                    # Get current position quantity
                    pos = await self.client.get_position(self.symbol)
                    if pos:
                        amt = float(pos.get("positionAmt", 0) or 0)
                        sl_qty = abs(amt)
                        if sl_qty > 0:
                            sl_order = await self.client.place_stop_market_order(
                                symbol=self.symbol,
                                side=sl_side,
                                quantity=sl_qty,
                                stop_price=float(evt.new_trail_stop),
                                position_side=position_side,
                            )
                            if sl_order.error:
                                self._logger.error(
                                    "[%s] Failed to update trailing stop: %s", self.symbol, sl_order.error
                                )
                            else:
                                self._logger.info(
                                    "[%s] Trailing stop updated on exchange: id=%s stop=%.8f",
                                    self.symbol,
                                    sl_order.order_id,
                                    float(evt.new_trail_stop),
                                )
                except Exception as e:
                    self._logger.error("[%s] Failed to update trailing stop: %s", self.symbol, e)

    async def _handle_open(self, evt: TradeEvent) -> None:
        """Handle an open event from V4LiveTrader (V5 logic)."""
        if self.event_mode in {"PANIC_EXIT", "REDUCE_ONLY"}:
            self._logger.warning("[%s] Open blocked by event mode: %s", self.symbol, self.event_mode)
            self.state.position_open = False
            return
        if self.event_mode == "FORCE_LONG" and evt.side.value != "LONG":
            self._logger.warning("[%s] Short open blocked by event mode FORCE_LONG", self.symbol)
            self.state.position_open = False
            return
        if self.event_mode == "FORCE_SHORT" and evt.side.value != "SHORT":
            self._logger.warning("[%s] Long open blocked by event mode FORCE_SHORT", self.symbol)
            self.state.position_open = False
            return

        self.state.entry_price = evt.entry_price
        self.state.position_open = True

        if self.dry_run:
            self._logger.info(
                "[%s] DRY RUN: Would open %s @ %.8f (SL=%.8f)",
                self.symbol,
                evt.side,
                evt.entry_price,
                evt.stop_loss,
            )
            return

        # Calculate position size based on risk
        try:
            balance = await self.client.get_usdt_balance()
            # Set fixed risk to 10 USD per trade
            risk_usd = 10.0
            self._logger.info("[%s] Using fixed risk: $%.2f USD", self.symbol, risk_usd)

            # Check total risk limit
            if self.risk_manager:
                if not self.risk_manager.check_total_risk(balance, risk_usd):
                    self._logger.warning(
                        "[%s] Opening position would exceed total risk limit (max 50%% of assets). Skipping.",
                        self.symbol
                    )
                    self.state.position_open = False
                    return

            # Quantity = risk_usd / stop_distance
            stop_distance = abs(evt.entry_price - evt.stop_loss)
            if stop_distance < 1e-12:
                self._logger.error("[%s] Stop distance too small, not opening", self.symbol)
                return

            quantity = risk_usd / stop_distance

            if evt.entry_price > 0 and self.max_notional_usd > 0:
                notional_cap_qty = self.max_notional_usd / float(evt.entry_price)
                if quantity > notional_cap_qty:
                    self._logger.info(
                        "[%s] Position size capped by max_notional_usd=$%.2f: qty %.6f -> %.6f",
                        self.symbol,
                        self.max_notional_usd,
                        quantity,
                        notional_cap_qty,
                    )
                    quantity = notional_cap_qty

            # Adjust quantity to meet Binance precision requirements
            try:
                exchange_info = await self.client.get_exchange_info(self.symbol)
                if exchange_info:
                    # Get quantity precision
                    for filter in exchange_info.get('filters', []):
                        if filter.get('filterType') == 'LOT_SIZE':
                            step_size = float(filter.get('stepSize', 0.00001))
                            # Round quantity to the nearest step
                            quantity = round(quantity / step_size) * step_size
                            self._logger.info(
                                "[%s] Adjusted quantity to meet precision requirements: %.8f",
                                self.symbol,
                                quantity,
                            )
                            break
            except Exception as e:
                self._logger.warning("[%s] Failed to get exchange info for precision adjustment: %s", self.symbol, e)

            # Ensure quantity is not zero
            if quantity <= 0:
                self._logger.error("[%s] Quantity is zero or negative, not opening", self.symbol)
                return

            # Place order
            side = "BUY" if evt.side.value == "LONG" else "SELL"
            position_side = "LONG" if evt.side.value == "LONG" else "SHORT"
            self._logger.info(
                "[%s] LIVE: Opening %s, qty=%.6f @ %.8f",
                self.symbol,
                side,
                quantity,
                evt.entry_price,
            )

            order = await self.client.place_market_order(
                self.symbol,
                side,
                quantity,
                position_side=position_side,
            )
            if order.error:
                self._logger.error("[%s] Order failed: %s", self.symbol, order.error)
                return

            self._logger.info(
                "[%s] Order filled: id=%s avg_price=%.8f",
                self.symbol,
                order.order_id,
                float(order.avg_price) if order.avg_price else 0,
            )

            try:
                await self.client.cancel_all_orders(self.symbol)
            except Exception as e:
                self._logger.warning("[%s] cancel_all_orders before SL: %s", self.symbol, e)

            sl_side = "SELL" if evt.side.value == "LONG" else "BUY"
            sl_qty = float(order.executed_qty) if order.executed_qty > 0 else float(quantity)
            sl_order = await self.client.place_stop_market_order(
                symbol=self.symbol,
                side=sl_side,
                quantity=sl_qty,
                stop_price=float(evt.stop_loss),
                position_side=position_side,
            )
            if sl_order.error:
                self._logger.error(
                    "[%s] Failed to place STOP_MARKET SL: %s", self.symbol, sl_order.error
                )
            else:
                self._logger.info(
                    "[%s] STOP_MARKET SL placed: id=%s stop=%.8f qty=%.6f",
                    self.symbol,
                    sl_order.order_id,
                    float(evt.stop_loss),
                    sl_qty,
                )

            # Add position to risk manager
            if self.risk_manager:
                position_risk = PositionRisk(
                    symbol=self.symbol,
                    risk_usd=risk_usd,
                    position_size=sl_qty,
                    entry_price=float(order.avg_price) if order.avg_price else evt.entry_price,
                    stop_loss=float(evt.stop_loss),
                    leverage=self.leverage
                )
                self.risk_manager.add_position(position_risk)
                self._logger.info(
                    "[%s] Position added to risk manager. Total risk: %.2f USD (%.2f%% of assets)",
                    self.symbol,
                    self.risk_manager.get_total_risk(),
                    self.risk_manager.get_total_risk_pct(balance)
                )

            # Record signal and trade after successful order placement
            if self.state_writer:
                from dashboard.state import SignalRecord
                signal = SignalRecord(
                    timestamp=time.time(),
                    symbol=self.symbol,
                    signal_type="V5",
                    side=evt.side.value,
                    omega=evt.omega if hasattr(evt, "omega") else 0.0,
                    entry_price=evt.entry_price,
                    action="executed",
                    reject_reason=""
                )
                self.state_writer.record_signal(signal)
                self.state_writer.flush()

        except Exception as e:
            self._logger.error("[%s] Failed to open position: %s", self.symbol, e)

    async def _handle_close(self, evt: TradeEvent) -> None:
        """Handle a close event from V4LiveTrader (V5 logic)."""
        self.state.position_open = False
        self.state.unrealized_pnl = 0.0
        cooldown_seconds = float(getattr(self.trader, "cooldown", 0) or 0) * 180.0
        outcome = "tp" if evt.pnl_r > 0 else "sl"
        _record_symbol_outcome(self.symbol, outcome, cooldown_seconds)

        # Record completed trade locally only in dry-run mode.
        # Live mode trade history is unified through exchange backfill / reconnect sync.
        if self.state_writer and self.dry_run:
            from dashboard.state import TradeRecord
            position_qty = 0.0
            trade = TradeRecord(
                signal_id=f"{self.symbol}_{int(time.time())}",
                symbol=self.symbol,
                side=evt.side.value if hasattr(evt, "side") else "",
                entry_price=evt.entry_price if hasattr(evt, "entry_price") else self.state.entry_price,
                exit_price=evt.exit_price if hasattr(evt, "exit_price") else self.state.last_price,
                quantity=evt.quantity if hasattr(evt, "quantity") else position_qty,
                pnl_usd=evt.pnl_usd if hasattr(evt, "pnl_usd") else 0.0,
                outcome="tp" if (hasattr(evt, "pnl_usd") and evt.pnl_usd > 0) else "sl",
                opened_at=evt.opened_at if hasattr(evt, "opened_at") else time.time() - 3600,
                closed_at=time.time(),
                omega_at_entry=evt.omega if hasattr(evt, "omega") else 0.0,
                signal_type="V5"
            )
            self.state_writer.record_trade(trade)
            self.state_writer.flush()

        if self.dry_run:
            self._logger.info(
                "[%s] DRY RUN: Would close (reason=%s, R=%.2f)",
                self.symbol,
                evt.event.value,
                evt.pnl_r,
            )
            return

        try:
            self._logger.info(
                "[%s] LIVE: Closing position (reason=%s entry=%.8f close=%.8f stop=%.8f best_r=%.4f risk=%.8f hold_bars=%s)",
                self.symbol,
                evt.event.value,
                float(getattr(evt, "entry_price", 0.0) or 0.0),
                float(getattr(evt, "close_price", 0.0) or 0.0),
                float(getattr(evt, "stop_loss", 0.0) or 0.0),
                float(getattr(evt, "best_r", 0.0) or 0.0),
                float(getattr(evt, "risk_distance", 0.0) or 0.0),
                getattr(evt, "hold_bars", "-"),
            )
            # Cancel all existing orders first
            try:
                await self.client.cancel_all_orders(self.symbol)
                self._logger.info("[%s] Cancelled all existing orders before closing", self.symbol)
            except Exception as e:
                self._logger.warning("[%s] Failed to cancel orders before closing: %s", self.symbol, e)
            # Close position
            result = await self.client.close_position(self.symbol)
            if result and result.error:
                self._logger.error("[%s] Close failed: %s", self.symbol, result.error)
            else:
                self._logger.info("[%s] Position closed successfully", self.symbol)

            # Remove position from risk manager
            if self.risk_manager:
                self.risk_manager.remove_position(self.symbol)
                # Get balance to calculate total risk percentage
                balance = await self.client.get_usdt_balance()
                self._logger.info(
                    "[%s] Position removed from risk manager. Total risk: %.2f USD (%.2f%% of assets)",
                    self.symbol,
                    self.risk_manager.get_total_risk(),
                    self.risk_manager.get_total_risk_pct(balance)
                )
        except Exception as e:
            self._logger.error("[%s] Failed to close position: %s", self.symbol, e)

    def get_status(self) -> dict[str, Any]:
        """Get agent status for monitoring."""
        trader_state = self.trader.get_state()
        pos = trader_state.get("position", {})

        return {
            "symbol": self.symbol,
            "ready": self._historical_loaded,
            "bar_count": self.trader.bar_count,
            "position_open": self.state.position_open,
            "position_side": pos.get("side", "NONE") if pos else "NONE",
            "position_pnl": self.state.unrealized_pnl,
            "last_price": self.state.last_price,
            "price_change_percent": self.state.price_change_percent,
            "v5_state": trader_state,
        }


def build_v5_trader(coin: str) -> V4LiveTrader:
    """Build a V4LiveTrader (V5 logic) from config for a specific coin."""
    config_filename = f"{coin.lower()}02_golden.json"
    config_path = ROOT / "config" / "strategies" / config_filename

    if not config_path.exists():
        raise FileNotFoundError(f"V5 config not found: {config_path}")

    return V4LiveTrader.from_config(str(config_path), coin=coin)


async def _apply_event_state(
    event_state: EventState,
    agents: dict[str, V5TradingAgent],
    state_writer: StateWriter,
    client: BinanceClient | None,
    dry_run: bool,
) -> EventState:
    current = event_state
    actionable = current.mode in EVENT_ACTIONABLE_MODES
    should_execute_now = current.requested_by in {"dashboard", "auto"} and current.status == "requested"

    for agent in agents.values():
        agent.event_mode = current.mode

    if not actionable or client is None:
        return current

    actions: list[str] = []
    for sym, agent in agents.items():
        try:
            status = agent.get_status()
            if not status.get("position_open"):
                continue
            position_side = str(status.get("position_side", "NONE") or "NONE").upper()
            should_close = current.mode == "PANIC_EXIT"
            if current.mode == "FORCE_LONG" and position_side == "SHORT":
                should_close = True
            if current.mode == "FORCE_SHORT" and position_side == "LONG":
                should_close = True
            if not should_close:
                continue
            actions.append(f"{sym}:{position_side}")
            if dry_run:
                logger.warning("[%s] DRY RUN event action: close due to %s", sym, current.mode)
                if state_writer:
                    state_writer.record_signal(SignalRecord(
                        timestamp=time.time(),
                        symbol=sym,
                        signal_type="EVENT_EXECUTOR",
                        side=current.mode,
                        omega=0.0,
                        entry_price=float(status.get("last_price", 0.0) or 0.0),
                        action="executed",
                        reject_reason=f"dry_run_close:{position_side}",
                    ))
                try:
                    agent.trader.force_flatten()
                except Exception:
                    pass
                agent.state.position_open = False
                continue
            await client.cancel_all_orders(sym)
            result = await client.close_position(sym)
            if result and result.error:
                logger.error("[%s] Event close failed under %s: %s", sym, current.mode, result.error)
                actions.append(f"{sym}:close_failed")
            else:
                logger.warning("[%s] Event close executed under %s", sym, current.mode)
                if state_writer:
                    state_writer.record_signal(SignalRecord(
                        timestamp=time.time(),
                        symbol=sym,
                        signal_type="EVENT_EXECUTOR",
                        side=current.mode,
                        omega=0.0,
                        entry_price=float(status.get("last_price", 0.0) or 0.0),
                        action="executed",
                        reject_reason=f"close:{position_side}",
                    ))
                try:
                    agent.trader.force_flatten()
                except Exception:
                    pass
                agent.state.position_open = False
        except Exception as e:
            logger.error("[%s] Event action failed under %s: %s", sym, current.mode, e)

    if should_execute_now and current.mode in {"FORCE_LONG", "FORCE_SHORT"} and current.ready_to_execute:
        open_side = "BUY" if current.mode == "FORCE_LONG" else "SELL"
        position_side = "LONG" if current.mode == "FORCE_LONG" else "SHORT"
        candidates = list(current.candidate_symbols[:EVENT_ENTRY_MAX_SYMBOLS])
        for sym in candidates:
            agent = agents.get(sym)
            if not agent:
                continue
            try:
                status = agent.get_status()
                if status.get("position_open"):
                    continue
                if dry_run:
                    actions.append(f"{sym}:dry_event_entry_{position_side}")
                    continue
                last_price = float(status.get("last_price", 0.0) or 0.0)
                if last_price <= 0:
                    last_price = float(state_writer._state.agents.get(sym).price if state_writer._state.agents.get(sym) else 0.0)
                if last_price <= 0:
                    continue
                quantity = EVENT_ENTRY_NOTIONAL_USD / last_price
                exchange_info = await client.get_exchange_info(sym)
                if exchange_info:
                    for filter_item in exchange_info.get("filters", []):
                        if filter_item.get("filterType") == "LOT_SIZE":
                            step_size = float(filter_item.get("stepSize", 0.00001) or 0.00001)
                            quantity = round(quantity / step_size) * step_size
                            break
                if quantity <= 0:
                    continue
                order = await client.place_market_order(
                    sym,
                    open_side,
                    quantity,
                    position_side=position_side,
                )
                if order.error:
                    logger.error("[%s] Event entry failed under %s: %s", sym, current.mode, order.error)
                    continue
                executed_qty = float(order.executed_qty) if order.executed_qty > 0 else float(quantity)
                entry_price = float(order.avg_price) if order.avg_price and order.avg_price > 0 else last_price
                stop_price = entry_price * (1.0 - EVENT_STOP_BUFFER_PCT) if position_side == "LONG" else entry_price * (1.0 + EVENT_STOP_BUFFER_PCT)
                sl_side = "SELL" if position_side == "LONG" else "BUY"
                sl_order = await client.place_stop_market_order(
                    symbol=sym,
                    side=sl_side,
                    quantity=executed_qty,
                    stop_price=stop_price,
                    position_side=position_side,
                )
                if sl_order.error:
                    logger.error("[%s] Event SL placement failed under %s: %s", sym, current.mode, sl_order.error)
                    actions.append(f"{sym}:sl_failed")
                if state_writer:
                    state_writer.record_signal(SignalRecord(
                        timestamp=time.time(),
                        symbol=sym,
                        signal_type="EVENT_EXECUTOR",
                        side=position_side,
                        omega=0.0,
                        entry_price=entry_price,
                        action="executed",
                        reject_reason=f"event_entry:{current.mode}",
                    ))
                actions.append(f"{sym}:event_entry_{position_side}")
            except Exception as e:
                logger.error("[%s] Event entry failed under %s: %s", sym, current.mode, e)

    current.last_applied_at = time.time()
    if current.requested_by == "auto" and should_execute_now:
        current.auto_cooldown_until = current.last_applied_at + AUTO_EVENT_COOLDOWN_SECONDS
        current.auto_ready_streak = 0
    current.status = "applied"
    current.message = ", ".join(actions) if actions else "no matching positions"
    state_writer._state.event_state = current
    return current


def _run_event_sentinel(
    current: EventState,
    state_writer: StateWriter,
    ticker_24h: dict[str, dict[str, float]],
) -> EventState:
    if current.mode in EVENT_ACTIONABLE_MODES and current.requested_by == "dashboard":
        return current

    balance = state_writer._state.balance
    triggers: list[str] = []
    next_mode = "NORMAL"

    if balance.total_balance > 0:
        if balance.margin_ratio >= 0.55:
            next_mode = "REDUCE_ONLY"
            triggers.append(f"margin_ratio={balance.margin_ratio:.2f}")
        upnl_limit = max(50.0, balance.total_balance * 0.03)
        if balance.unrealized_pnl <= -upnl_limit:
            next_mode = "REDUCE_ONLY"
            triggers.append(f"upnl={balance.unrealized_pnl:.2f}")

    abnormal_symbols = [
        sym for sym, item in ticker_24h.items()
        if abs(float(item.get("priceChangePercent", 0.0) or 0.0)) >= 4.0
    ]
    rising_symbols = [
        sym for sym, item in ticker_24h.items()
        if float(item.get("priceChangePercent", 0.0) or 0.0) >= 2.0
    ]
    falling_symbols = [
        sym for sym, item in ticker_24h.items()
        if float(item.get("priceChangePercent", 0.0) or 0.0) <= -2.0
    ]
    bias = "WAIT"
    confidence = 0.0
    bias_reason = "breadth_neutral"
    core_weights = {"BTCUSDT": 1.0, "ETHUSDT": 0.9, "SOLUSDT": 0.8}
    snapshots = state_writer._state.agents
    price_history = state_writer._state.price_history
    omega_history = state_writer._state.omega_history
    core_score = 0.0
    core_parts: list[str] = []
    core_candidates: list[tuple[str, float]] = []
    for sym, weight in core_weights.items():
        snap = snapshots.get(sym)
        if not snap:
            continue
        pct = float(getattr(snap, "price_change_percent", 0.0) or getattr(snap, "price_change_pct", 0.0) or 0.0)
        omega = float(getattr(snap, "omega", 0.0) or 0.0)
        signal = 0.0
        recent_prices = price_history.get(sym, [])
        short_move = 0.0
        if len(recent_prices) >= 4:
            start_price = float(recent_prices[-4][1] or 0.0)
            end_price = float(recent_prices[-1][1] or 0.0)
            if start_price > 0 and end_price > 0:
                short_move = (end_price - start_price) / start_price * 100.0
        recent_omegas = omega_history.get(sym, [])
        omega_trend = 0.0
        if len(recent_omegas) >= 3:
            omega_trend = float(recent_omegas[-1][1] or 0.0) - float(recent_omegas[-3][1] or 0.0)

        if pct >= 0.35:
            signal += 1.0
        elif pct <= -0.35:
            signal -= 1.0
        if short_move >= 0.18:
            signal += 0.8
        elif short_move <= -0.18:
            signal -= 0.8
        if omega >= 2.8:
            signal += 0.5
        elif 0 < omega <= 1.2:
            signal -= 0.5
        if omega_trend >= 0.35:
            signal += 0.3
        elif omega_trend <= -0.35:
            signal -= 0.3
        if abs(signal) > 1e-9:
            core_score += weight * signal
            core_parts.append(f"{sym.replace('USDT','')}:{pct:+.2f}%/{short_move:+.2f}%/Ω{omega:.1f}")
            core_candidates.append((sym, signal * weight))

    omega_long = sum(1 for snap in snapshots.values() if float(getattr(snap, "omega", 0.0) or 0.0) >= 2.8)
    omega_short = sum(1 for snap in snapshots.values() if 0 < float(getattr(snap, "omega", 0.0) or 0.0) <= 1.2)
    ready_to_execute = False
    candidate_symbols: list[str] = []
    execute_hint = "等待更强确认"

    if len(rising_symbols) >= 3 and len(rising_symbols) > len(falling_symbols) and core_score > 0.8:
        bias = "LONG"
        confidence = min(0.98, 0.35 + 0.08 * len(rising_symbols) + min(core_score, 2.0) * 0.12 + min(omega_long, 4) * 0.03)
        bias_reason = f"broad_rise={','.join(rising_symbols[:4])}; core={'; '.join(core_parts[:3])}"
    elif len(falling_symbols) >= 3 and len(falling_symbols) > len(rising_symbols) and core_score < -0.8:
        bias = "SHORT"
        confidence = min(0.98, 0.35 + 0.08 * len(falling_symbols) + min(abs(core_score), 2.0) * 0.12 + min(omega_short, 4) * 0.03)
        bias_reason = f"broad_fall={','.join(falling_symbols[:4])}; core={'; '.join(core_parts[:3])}"
    elif core_score > 1.6 and omega_long >= 3:
        bias = "LONG"
        confidence = min(0.9, 0.45 + min(core_score, 2.5) * 0.14)
        bias_reason = f"core_lead_long={'; '.join(core_parts[:3])}"
    elif core_score < -1.6 and omega_short >= 3:
        bias = "SHORT"
        confidence = min(0.9, 0.45 + min(abs(core_score), 2.5) * 0.14)
        bias_reason = f"core_lead_short={'; '.join(core_parts[:3])}"
    if bias == "LONG" and confidence >= 0.62:
        ready_to_execute = True
        candidate_symbols = [sym for sym, score in sorted(core_candidates, key=lambda x: x[1], reverse=True) if score > 0][:3]
        execute_hint = "平空保多，可按建议执行 FORCE_LONG"
    elif bias == "SHORT" and confidence >= 0.62:
        ready_to_execute = True
        candidate_symbols = [sym for sym, score in sorted(core_candidates, key=lambda x: x[1]) if score < 0][:3]
        execute_hint = "平多保空，可按建议执行 FORCE_SHORT"
    elif bias != "WAIT":
        candidate_symbols = [sym for sym, _ in sorted(core_candidates, key=lambda x: abs(x[1]), reverse=True)[:2]]
        execute_hint = "已有方向偏向，但建议继续观察确认"
    if next_mode == "NORMAL" and len(abnormal_symbols) >= 3:
        next_mode = "EVENT_MONITORING"
        triggers.append(f"broad_move={','.join(abnormal_symbols[:4])}")

    if next_mode == "NORMAL":
        if current.requested_by == "sentinel" and current.mode in {"EVENT_MONITORING", "REDUCE_ONLY"}:
            return EventState(
                mode="NORMAL",
                execution_mode=current.execution_mode,
                auto_ready_streak=0,
                auto_cooldown_until=current.auto_cooldown_until,
                requested_by="sentinel",
                reason="conditions_normalized",
                bias=bias,
                confidence=confidence,
                bias_reason=bias_reason,
                ready_to_execute=ready_to_execute,
                candidate_symbols=candidate_symbols,
                execute_hint=execute_hint,
                updated_at=time.time(),
                last_applied_at=current.last_applied_at,
                status="normalized",
                message="sentinel cleared",
            )
        return current

    reason = "; ".join(triggers)
    if current.mode == next_mode and current.reason == reason and current.requested_by == "sentinel":
        return current

    return EventState(
        mode=next_mode,
        execution_mode=current.execution_mode,
        auto_ready_streak=current.auto_ready_streak,
        auto_cooldown_until=current.auto_cooldown_until,
        requested_by="sentinel",
        reason=reason,
        bias=bias,
        confidence=confidence,
        bias_reason=bias_reason,
        ready_to_execute=ready_to_execute,
        candidate_symbols=candidate_symbols,
        execute_hint=execute_hint,
        updated_at=time.time(),
        last_applied_at=current.last_applied_at,
        status="triggered",
        message="automatic sentinel trigger",
    )


async def run_v5_trading_system(
    symbols: list[str],
    api_key: str,
    api_secret: str,
    dry_run: bool = True,
    testnet: bool = False,
    leverage: int = DEFAULT_LEVERAGE,
    max_notional_usd: float = 10.0,
) -> None:
    """Main V5 trading loop."""
    logger.info("=" * 60)
    logger.info("V5 TRADING SYSTEM - FULL V5LIVETRADER INTEGRATION")
    logger.info("=" * 60)
    logger.info("Symbols: %s", ", ".join(symbols))
    logger.info("Mode: %s", "DRY RUN" if dry_run else "LIVE TRADING")
    logger.info("Testnet: %s", testnet)
    logger.info("Leverage: %dx", leverage)
    logger.info("Max notional per trade: $%.2f", max_notional_usd)
    logger.info("=" * 60)

    # Initialize Binance client
    client = BinanceClient(
        api_key=api_key,
        api_secret=api_secret,
        testnet=testnet,
    )

    # Initialize dashboard state writer
    state_writer = StateWriter()

    # Initialize risk manager
    risk_manager = RiskManager(max_total_risk_pct=0.5)  # 50% max total risk

    # Build agents (one per symbol)
    agents: dict[str, V5TradingAgent] = {}
    last_exchange_backfill_ts = 0.0
    exchange_backfill_cooldown_s = 600.0

    async with client:
        if not dry_run:
            try:
                await client.set_position_mode(hedge_mode=True)
                logger.info("Position mode set: hedge_mode=True")
            except Exception as e:
                logger.warning("set_position_mode(hedge_mode=True): %s", e)

        # Set leverage for all symbols
        if not dry_run:
            for sym in symbols:
                try:
                    try:
                        await client.set_margin_type(sym, margin_type="ISOLATED")
                    except Exception as e:
                        logger.warning("[%s] set_margin_type: %s", sym, e)
                    await client.set_leverage(sym, leverage)
                    logger.info("[%s] Leverage set to %dx", sym, leverage)
                except Exception as e:
                    logger.warning("[%s] set_leverage: %s", sym, e)

        # Initialize each agent
        for sym in symbols:
            base_coin = sym.replace("USDT", "")
            trader = build_v5_trader(base_coin)
            agent = V5TradingAgent(
                symbol=sym,
                trader=trader,
                binance_client=client,
                dry_run=dry_run,
                leverage=leverage,
                max_notional_usd=max_notional_usd,
                state_writer=state_writer,
                risk_manager=risk_manager,
            )
            agents[sym] = agent
            logger.info("[%s] V5 agent created", sym)

        # Load historical data for all agents
        startup_kline_pace_s = 0.2
        for sym, agent in agents.items():
            try:
                klines = await client.get_klines(sym, interval="3m", limit=500)
                await agent.initialize(klines)
                await asyncio.sleep(startup_kline_pace_s)
            except Exception as e:
                logger.error("[%s] Failed to load history: %s", sym, e)

        logger.info("All %d V5 agents initialized", len(agents))

        def _prioritized_backfill_symbols(limit: int) -> list[str]:
            prioritized_symbols: list[str] = []
            persisted_agents = state_writer._state.agents
            active_symbols = list(agents.keys())

            for sym in active_symbols:
                snap = persisted_agents.get(sym)
                if snap and snap.position_open and sym not in prioritized_symbols:
                    prioritized_symbols.append(sym)

            for trade in reversed(state_writer._state.trades):
                sym = trade.symbol
                if sym in agents and sym not in prioritized_symbols:
                    prioritized_symbols.append(sym)
                if len(prioritized_symbols) >= limit:
                    break

            for sym in active_symbols:
                if sym not in prioritized_symbols:
                    prioritized_symbols.append(sym)
                if len(prioritized_symbols) >= limit:
                    break

            return prioritized_symbols[:limit]

        async def _run_exchange_trade_backfill(reason: str) -> None:
            nonlocal last_exchange_backfill_ts
            if dry_run:
                return
            now_ts = time.time()
            if now_ts - last_exchange_backfill_ts < exchange_backfill_cooldown_s:
                logger.info(
                    "Skipping exchange trade backfill (%s); cooldown %.0fs remaining",
                    reason,
                    exchange_backfill_cooldown_s - (now_ts - last_exchange_backfill_ts),
                )
                return
            try:
                if reason == "startup":
                    backfill_symbols = _prioritized_backfill_symbols(4)
                elif reason == "ws_reconnect":
                    backfill_symbols = _prioritized_backfill_symbols(6)
                else:
                    backfill_symbols = list(agents.keys())
                backfilled = await _backfill_trade_history_from_exchange(
                    state_writer,
                    client,
                    backfill_symbols,
                )
                last_exchange_backfill_ts = now_ts
                logger.info(
                    "Exchange trade backfill completed (%s): %d completed trades added",
                    reason,
                    backfilled,
                )
                if backfilled > 0:
                    state_writer.flush()
            except Exception as e:
                logger.warning("Exchange trade backfill failed (%s): %s", reason, e)

        await _run_exchange_trade_backfill("startup")

        # Set up WebSocket stream
        ws_manager = MultiStreamManager(
            symbols=symbols,
            interval="3m",
            testnet=testnet,
        )

        # Register callbacks
        for sym, agent in agents.items():
            ws_manager.register_callback(sym, agent.on_kline)

        async def _on_ws_reconnect() -> None:
            logger.warning("WebSocket reconnect detected, synchronizing positions from exchange...")
            for sym, agent in agents.items():
                try:
                    await agent.sync_position_from_exchange()
                except Exception as e:
                    logger.error("[%s] reconnect sync failed: %s", sym, e)
            await _run_exchange_trade_backfill("ws_reconnect")

        ws_manager.register_reconnect_callback(_on_ws_reconnect)

        # Start heartbeat task
        heartbeat_task = asyncio.create_task(
            _v5_heartbeat_loop(
                agents,
                HEARTBEAT_INTERVAL_S,
                state_writer,
                dry_run,
                client,
            )
        )

        # Start WebSocket
        try:
            logger.info("Starting WebSocket stream for %d symbols...", len(agents))
            # Wait for WebSocket to run indefinitely
            await ws_manager.start()
        except asyncio.CancelledError:
            logger.info("V5 Trading system shutting down...")
        finally:
            # Cancel heartbeat task
            if heartbeat_task:
                heartbeat_task.cancel()
                try:
                    await heartbeat_task
                except asyncio.CancelledError:
                    pass
            # Stop WebSocket
            if ws_manager:
                await ws_manager.stop()
            logger.info("V5 Trading system stopped.")


async def _v5_heartbeat_loop(
    agents: dict[str, V5TradingAgent],
    interval: float,
    state_writer: StateWriter,
    dry_run: bool = True,
    client: BinanceClient | None = None,
) -> None:
    """Heartbeat for V5 system."""
    last_review_date = None
    initial_balance_saved = False
    last_ticker_sync_ts = 0.0
    ticker_sync_interval_s = 30.0
    cached_ticker_24h: dict[str, dict[str, float]] = {}
    last_account_sync_ts = 0.0
    account_sync_interval_s = 30.0
    cached_account_info: dict[str, Any] | None = None
    last_position_sync_ts = 0.0
    position_sync_interval_s = 30.0
    cached_positions: dict[str, dict[str, Any] | None] = {}
    last_recovery_init_ts = 0.0
    recovery_init_interval_s = 120.0
    recovery_init_batch_size = 2
    recovery_init_pace_s = 0.5
    last_event_signature = ""
    while True:
        await asyncio.sleep(interval)
        try:
            logger.info("-" * 40)
            logger.info("V5 HEARTBEAT @ %s UTC", time.strftime("%H:%M:%S", time.gmtime()))

            now_ts = time.time()
            event_state = read_event_state()
            event_signature = f"{event_state.mode}|{event_state.updated_at:.3f}|{event_state.reason}"
            if event_signature != last_event_signature:
                logger.warning(
                    "[Event] mode=%s by=%s reason=%s status=%s",
                    event_state.mode,
                    event_state.requested_by or "system",
                    event_state.reason or "—",
                    event_state.status,
                )
                last_event_signature = event_signature
            event_state = await _apply_event_state(event_state, agents, state_writer, client, dry_run)
            state_writer._state.event_state = event_state

            ticker_24h: dict[str, dict[str, float]] = cached_ticker_24h
            if client:
                try:
                    if not cached_ticker_24h or now_ts - last_ticker_sync_ts >= ticker_sync_interval_s:
                        cached_ticker_24h = await client.get_24hr_tickers(DEFAULT_SYMBOLS)
                        last_ticker_sync_ts = now_ts
                    ticker_24h = cached_ticker_24h
                except Exception as e:
                    logger.warning("  [Ticker24h] Sync failed: %s", e)

            event_state = _run_event_sentinel(event_state, state_writer, ticker_24h)
            auto_cooldown_ready = time.time() >= float(event_state.auto_cooldown_until or 0.0)
            auto_gate_ready = (
                event_state.execution_mode == "auto"
                and event_state.requested_by == "sentinel"
                and event_state.ready_to_execute
                and event_state.bias in {"LONG", "SHORT"}
                and event_state.confidence >= AUTO_EVENT_MIN_CONFIDENCE
                and auto_cooldown_ready
            )
            event_state.auto_ready_streak = (event_state.auto_ready_streak + 1) if auto_gate_ready else 0
            if (
                auto_gate_ready
                and event_state.auto_ready_streak >= AUTO_EVENT_READY_STREAK
                and event_state.updated_at > float(event_state.last_applied_at or 0.0)
            ):
                event_state = EventState(
                    mode="FORCE_LONG" if event_state.bias == "LONG" else "FORCE_SHORT",
                    execution_mode=event_state.execution_mode,
                    auto_ready_streak=event_state.auto_ready_streak,
                    auto_cooldown_until=event_state.auto_cooldown_until,
                    requested_by="auto",
                    reason=f"auto_execute:{event_state.bias} | {event_state.reason}",
                    bias=event_state.bias,
                    confidence=event_state.confidence,
                    bias_reason=event_state.bias_reason,
                    ready_to_execute=event_state.ready_to_execute,
                    candidate_symbols=list(event_state.candidate_symbols),
                    execute_hint=event_state.execute_hint,
                    updated_at=event_state.updated_at,
                    last_applied_at=event_state.last_applied_at,
                    status="requested",
                    message="auto executor armed",
                )
            state_writer._state.event_state = event_state

            if client and not dry_run:
                try:
                    if cached_account_info is None or now_ts - last_account_sync_ts >= account_sync_interval_s:
                        cached_account_info = await client.get_account_info()
                        last_account_sync_ts = now_ts
                    account_info = cached_account_info or {}
                    total_balance = float(account_info.get("totalWalletBalance", 0))
                    if not initial_balance_saved:
                        state_writer._state.balance.initial_balance = total_balance
                        initial_balance_saved = True
                        logger.info("  [Balance] Initial balance saved: $%.2f", total_balance)
                    state_writer._state.balance = AccountBalance(
                        total_balance=total_balance,
                        available_balance=float(account_info.get("availableBalance", 0)),
                        margin_used=float(account_info.get("totalInitialMargin", 0)),
                        unrealized_pnl=float(account_info.get("totalUnrealizedProfit", 0)),
                        margin_ratio=float(account_info.get("totalMaintMargin", 0))
                        / float(account_info.get("totalMarginBalance", 1) or 1),
                        initial_balance=state_writer._state.balance.initial_balance,
                        timestamp=time.time(),
                    )
                    logger.info(
                        "  [Balance] total=$%.2f avail=$%.2f upnl=$%.2f",
                        state_writer._state.balance.total_balance,
                        state_writer._state.balance.available_balance,
                        state_writer._state.balance.unrealized_pnl,
                    )
                except Exception as e:
                    logger.error("  [Balance] Sync failed: %s", e)

                exchange_positions: dict[str, dict[str, Any] | None] = cached_positions
                if now_ts - last_position_sync_ts >= position_sync_interval_s or not cached_positions:
                    try:
                        all_positions = await client.get_positions()
                        refreshed_positions = {
                            str(p.get("symbol")): p
                            for p in all_positions
                            if str(p.get("symbol", "")) in agents and float(p.get("positionAmt", 0) or 0) != 0
                        }
                        cached_positions = {sym: refreshed_positions.get(sym) for sym in agents.keys()}
                        last_position_sync_ts = now_ts
                    except Exception as e:
                        logger.warning("[Positions] get_positions reconcile failed: %s", e)
                exchange_positions = cached_positions
            elif dry_run:
                if not initial_balance_saved:
                    state_writer._state.balance.initial_balance = 10000.0
                    initial_balance_saved = True
                    logger.info("  [Balance] Initial balance saved (dry run): $10000.00")
                state_writer._state.balance = AccountBalance(
                    total_balance=10000.0,
                    available_balance=8500.0,
                    margin_used=1200.0,
                    unrealized_pnl=300.0,
                    margin_ratio=0.12,
                    initial_balance=state_writer._state.balance.initial_balance,
                    timestamp=time.time(),
                )

            if client:
                unready_agents = [agent for agent in agents.values() if not agent.is_ready]
                if unready_agents and now_ts - last_recovery_init_ts >= recovery_init_interval_s:
                    recovery_batch = unready_agents[:recovery_init_batch_size]
                    logger.warning(
                        "Attempting recovery initialization for %d/%d unready agents...",
                        len(recovery_batch),
                        len(unready_agents),
                    )
                    for agent in recovery_batch:
                        try:
                            klines = await client.get_klines(agent.symbol, interval="3m", limit=500)
                            await agent.initialize(klines)
                            await asyncio.sleep(recovery_init_pace_s)
                        except Exception as e:
                            logger.warning("[%s] recovery initialize failed: %s", agent.symbol, e)
                    last_recovery_init_ts = now_ts

            active_symbols = set(agents.keys())
            for sym, agent in agents.items():
                try:
                    status = agent.get_status()
                    agent_leverage = getattr(agent, "leverage", DEFAULT_LEVERAGE)
                    v5_state = status.get("v5_state", {})
                    indicators = v5_state.get("indicators", {})
                    omega = indicators.get("omega", 0.0) if indicators else 0.0
                    omega_display = float(omega or 0.0)
                    position = v5_state.get("position") or {}
                    ticker_data = ticker_24h.get(sym, {})
                    price_change_pct = float(ticker_data.get("priceChangePercent", status.get("price_change_percent", 0.0)) or 0.0)
                    last_price = float(ticker_data.get("lastPrice", status.get("last_price", 0.0)) or 0.0)

                    exchange_position_open = None
                    exchange_position_side = None
                    exchange_position_qty = None
                    exchange_entry_price = None
                    exchange_upnl = None
                    if client and not dry_run:
                        pos = exchange_positions.get(sym)
                        if pos:
                            amt = float(pos.get("positionAmt", 0) or 0)
                            exchange_position_open = amt != 0
                            exchange_position_side = "BUY" if amt > 0 else "SELL"
                            exchange_position_qty = abs(amt)
                            exchange_entry_price = float(pos.get("entryPrice", 0) or 0)
                            exchange_upnl = float(pos.get("unRealizedProfit", 0) or 0)
                        else:
                            exchange_position_open = False

                    if exchange_position_open is False and status.get("position_open"):
                        logger.warning(
                            "[%s] Position desync detected: internal=OPEN exchange=NONE. Forcing flatten.",
                            sym,
                        )
                        try:
                            agent.trader.force_flatten()
                        except Exception as e:
                            logger.warning("[%s] force_flatten failed: %s", sym, e)
                        status["position_open"] = False
                        status["position_side"] = "NONE"
                        status["position_pnl"] = 0.0

                    if exchange_position_open:
                        status["position_open"] = True
                        status["position_side"] = exchange_position_side or status.get("position_side")
                        status["position_pnl"] = exchange_upnl if exchange_upnl is not None else status.get("position_pnl")

                    logger.info(
                        "  [%s] ready=%s price=%.2f omega=%.4f pos=%s events=%d",
                        sym,
                        status["ready"],
                        last_price,
                        omega_display,
                        "OPEN" if status["position_open"] else "NONE",
                        len(agent.state.last_events),
                    )

                    margin_used = 0.0
                    position_sl = 0.0
                    if status["position_open"] and position:
                        position_sl = float(position.get("stop_loss", 0.0) or 0.0)
                        entry_price = exchange_entry_price if exchange_entry_price and exchange_entry_price > 0 else float(position.get("entry_price", 0.0) or 0.0)
                        qty = exchange_position_qty if exchange_position_qty and exchange_position_qty > 0 else float(position.get("entry_qty", 0.0) or 0.0)
                        if entry_price > 0 and qty > 0:
                            notional_value = abs(entry_price * qty)
                            margin_used = notional_value / agent_leverage

                    snap = AgentSnapshot(
                        symbol=sym,
                        ready=status["ready"],
                        bar_count=status["bar_count"],
                        price=last_price,
                        price_change_percent=price_change_pct,
                        price_change_pct=price_change_pct,
                        omega=omega_display,
                        kappa=0.0,
                        position_open=status["position_open"],
                        position_side=status["position_side"],
                        position_entry=exchange_entry_price or float(position.get("entry_price", 0.0) or 0.0),
                        position_qty=exchange_position_qty or float(position.get("entry_qty", 0.0) or 0.0),
                        position_pnl=status["position_pnl"],
                        position_sl=position_sl,
                        leverage=agent_leverage,
                        margin_used=margin_used,
                        last_signal="V5",
                        cooldown_active=False,
                        consecutive_sl=0,
                        timestamp=time.time(),
                    )
                    state_writer.update_agent(snap)
                except Exception as e:
                    logger.exception("[%s] Heartbeat snapshot failed: %s", sym, e)

            state_writer._state.agents = {
                sym: snap for sym, snap in state_writer._state.agents.items() if sym in active_symbols
            }

            current_date = time.strftime("%Y-%m-%d", time.gmtime())
            if current_date != last_review_date:
                logger.info("Generating daily review for %s...", current_date)
                _generate_daily_review(state_writer._state, current_date)
                last_review_date = current_date

            state_writer._state.dry_run = dry_run
            state_writer.flush()
            logger.info("-" * 40)
        except Exception as e:
            logger.exception("Heartbeat loop failed: %s", e)


def _generate_daily_review(state: StateWriter._state.__class__, review_date: str) -> None:
    """Generate daily review for the given date."""
    from dashboard.state import DailyReview, CoinReviewStats, FactorSuggestion

    # Filter trades for the review date
    review_start = time.mktime(time.strptime(review_date, "%Y-%m-%d"))
    review_end = review_start + 86400  # 24 hours
    
    daily_trades = [t for t in state.trades if review_start <= t.closed_at < review_end]
    daily_signals = [s for s in state.signals if review_start <= s.timestamp < review_end]
    
    # Group trades by symbol
    trades_by_symbol = {}
    for trade in daily_trades:
        if trade.symbol not in trades_by_symbol:
            trades_by_symbol[trade.symbol] = []
        trades_by_symbol[trade.symbol].append(trade)
    
    # Group signals by symbol
    signals_by_symbol = {}
    for signal in daily_signals:
        if signal.symbol not in signals_by_symbol:
            signals_by_symbol[signal.symbol] = []
        signals_by_symbol[signal.symbol].append(signal)
    
    # Generate coin review stats
    coin_stats = []
    total_pnl = 0.0
    total_trades = 0
    total_wins = 0
    
    for symbol in trades_by_symbol:
        trades = trades_by_symbol[symbol]
        signals = signals_by_symbol.get(symbol, [])
        
        trade_count = len(trades)
        win_count = sum(1 for t in trades if t.outcome == "tp")
        loss_count = trade_count - win_count
        win_rate = win_count / trade_count if trade_count > 0 else 0.0
        
        symbol_pnl = sum(t.pnl_usd for t in trades)
        total_pnl += symbol_pnl
        total_trades += trade_count
        total_wins += win_count
        
        avg_win = sum(t.pnl_usd for t in trades if t.outcome == "tp") / win_count if win_count > 0 else 0.0
        avg_loss = sum(t.pnl_usd for t in trades if t.outcome == "sl") / loss_count if loss_count > 0 else 0.0
        
        gross_profit = sum(t.pnl_usd for t in trades if t.outcome == "tp")
        gross_loss = abs(sum(t.pnl_usd for t in trades if t.outcome == "sl"))
        profit_factor = gross_profit / gross_loss if gross_loss > 0 else float("inf")
        
        signal_count = len(signals)
        signal_hit_rate = trade_count / signal_count if signal_count > 0 else 0.0
        
        avg_omega_at_entry = sum(t.omega_at_entry for t in trades) / trade_count if trade_count > 0 else 0.0
        best_trade_pnl = max(t.pnl_usd for t in trades) if trades else 0.0
        worst_trade_pnl = min(t.pnl_usd for t in trades) if trades else 0.0
        
        # Calculate average hold time in minutes
        avg_hold_time_min = 0.0
        if trades:
            total_hold_time = sum(t.closed_at - t.opened_at for t in trades)
            avg_hold_time_min = total_hold_time / trade_count / 60
        
        coin_stat = CoinReviewStats(
            symbol=symbol,
            trade_count=trade_count,
            win_count=win_count,
            loss_count=loss_count,
            win_rate=win_rate,
            total_pnl=symbol_pnl,
            avg_win=avg_win,
            avg_loss=avg_loss,
            profit_factor=profit_factor,
            signal_count=signal_count,
            signal_hit_rate=signal_hit_rate,
            avg_omega_at_entry=avg_omega_at_entry,
            best_trade_pnl=best_trade_pnl,
            worst_trade_pnl=worst_trade_pnl,
            avg_hold_time_min=avg_hold_time_min
        )
        coin_stats.append(coin_stat)
    
    # Generate suggestions
    suggestions = []
    # Example suggestion: adjust omega threshold if win rate is low
    if total_trades > 0:
        overall_win_rate = total_wins / total_trades
        if overall_win_rate < 0.5:
            suggestions.append(FactorSuggestion(
                factor_name="omega_vacuum_threshold",
                current_value=2.8,
                suggested_value=3.0,
                reason=f"Overall win rate is low ({overall_win_rate:.2f}). Increasing omega threshold may filter out weak signals.",
                impact_estimate="Expected to increase win rate by 5-10%.",
                confidence=0.6
            ))
    
    # Create daily review
    daily_review = DailyReview(
        review_date=review_date,
        generated_at=time.time(),
        coin_stats=coin_stats,
        total_pnl=total_pnl,
        total_trades=total_trades,
        overall_win_rate=total_wins / total_trades if total_trades > 0 else 0.0,
        suggestions=suggestions,
        applied=False
    )
    
    # Add to state
    state.reviews.append(daily_review)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="V5 Trading System")
    parser.add_argument(
        "--symbols",
        nargs="+",
        default=DEFAULT_SYMBOLS,
        help="Trading symbols (default: BTC ETH SOL BNB XRP DOGE)",
    )
    parser.add_argument(
        "--live",
        action="store_true",
        help="Enable live trading (default: dry run)",
    )
    parser.add_argument(
        "--testnet",
        action="store_true",
        help="Use Binance testnet",
    )
    parser.add_argument(
        "--leverage",
        type=int,
        default=DEFAULT_LEVERAGE,
        help=f"Leverage multiplier (default: {DEFAULT_LEVERAGE})",
    )
    parser.add_argument(
        "--log-level",
        default="INFO",
        choices=["DEBUG", "INFO", "WARNING", "ERROR"],
        help="Log level (default: INFO)",
    )
    parser.add_argument(
        "--api-key",
        default="",
        help="Binance API key (or set BINANCE_API_KEY env var)",
    )
    parser.add_argument(
        "--api-secret",
        default="",
        help="Binance API secret (or set BINANCE_API_SECRET env var)",
    )
    parser.add_argument(
        "--max-notional-usd",
        type=float,
        default=float(os.environ.get("MAX_NOTIONAL_USD_PER_TRADE", "10") or 10),
        help="Max notional per trade in USDT (default: 10; or set MAX_NOTIONAL_USD_PER_TRADE)",
    )
    return parser.parse_args()


def main() -> None:
    env_path = Path(__file__).resolve().parent / ".env"
    if env_path.exists():
        load_dotenv(env_path)

    args = parse_args()
    setup_logging(level=args.log_level)

    if not args.api_key:
        if args.testnet:
            args.api_key = os.environ.get("BINANCE_TESTNET_API_KEY", "") or os.environ.get(
                "BINANCE_API_KEY", ""
            )
        else:
            args.api_key = os.environ.get("BINANCE_API_KEY", "")
    if not args.api_secret:
        if args.testnet:
            args.api_secret = os.environ.get(
                "BINANCE_TESTNET_API_SECRET", ""
            ) or os.environ.get("BINANCE_API_SECRET", "")
        else:
            args.api_secret = os.environ.get("BINANCE_API_SECRET", "")

    dry_run = not args.live
    if not dry_run and (not args.api_key or not args.api_secret):
        logger.error(
            "Live trading requires BINANCE_API_KEY and BINANCE_API_SECRET."
        )
        sys.exit(1)

    (ROOT / "data").mkdir(exist_ok=True)

    loop = asyncio.new_event_loop()

    def shutdown_handler(sig: int, frame: Any) -> None:
        logger.info("Received signal %s, shutting down...", sig)
        for task in asyncio.all_tasks(loop):
            task.cancel()

    signal.signal(signal.SIGINT, shutdown_handler)
    signal.signal(signal.SIGTERM, shutdown_handler)

    try:
        loop.run_until_complete(
            run_v5_trading_system(
                symbols=args.symbols,
                api_key=args.api_key,
                api_secret=args.api_secret,
                dry_run=dry_run,
                testnet=args.testnet,
                leverage=args.leverage,
                max_notional_usd=args.max_notional_usd,
            )
        )
    except KeyboardInterrupt:
        logger.info("Keyboard interrupt, exiting...")
    finally:
        loop.close()


if __name__ == "__main__":
    main()
