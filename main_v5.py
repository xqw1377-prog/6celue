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

_ROOT = Path(__file__).absolute().parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))
for _p in list(sys.path):
    try:
        if not _p:
            continue
        try:
            if Path(_p).absolute() == _ROOT:
                continue
        except Exception:
            pass
        rp = str(Path(_p).resolve()).lower()
        if "\\6celue_v5\\" in rp and ".venv\\" not in rp and "_old" not in rp:
            sys.path.remove(_p)
    except Exception:
        pass

from dotenv import find_dotenv, load_dotenv

DEFAULT_LEVERAGE = 60
HEARTBEAT_INTERVAL_S = 10
from dashboard.state import AccountBalance, AgentSnapshot, DashboardState, EventState, FundAllocation, SignalRecord, StateWriter, TradeRecord, read_event_state, verify_state_stability
from dashboard.state import STATE_DIR as DASHBOARD_STATE_DIR
from engine.trader import V4LiveTrader, Bar, EventType, TradeEvent
from engine.risk_manager import RiskManager, PositionRisk
from engine.alpha_override import BTCDirectionManager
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
    "ZECUSDT",
    "ENJUSDT",
    "AVAXUSDT",
    "WLDUSDT",
    "NEARUSDT",
    "SUIUSDT",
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

# [P1] 杠杆熔断配置
DEFAULT_MAX_LEVERAGE = 50          # 默认最高50x
HIGH_CONFIDENCE_MAX_LEVERAGE = 60  # 高信心最高60x
SIGNAL_STRENGTH_THRESHOLD = 3.0    # 高信心信号强度阈值
RELATIVE_STRENGTH_THRESHOLD = 1.5  # 相对强弱阈值


def _ensure_entry_time(v5_state: dict, exchange_update_time: float) -> dict:
    """If v5_state.position has no entry_time, inject exchange updateTime as fallback."""
    if not isinstance(v5_state, dict):
        return v5_state
    pos = v5_state.get("position")
    if isinstance(pos, dict) and pos.get("entry_time"):
        return v5_state  # already has entry_time
    if exchange_update_time > 0:
        # Binance updateTime is in milliseconds
        if pos is None:
            v5_state = dict(v5_state)
            v5_state["position"] = {"entry_time": exchange_update_time / 1000.0}
        else:
            pos = dict(pos)
            pos["entry_time"] = exchange_update_time / 1000.0
            v5_state = dict(v5_state)
            v5_state["position"] = pos
    return v5_state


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
    start_ts: float,
) -> int:
    """Backfill missing completed trades from recent Binance user trade history."""
    existing_ids = {t.signal_id for t in state_writer._state.trades}
    added = 0

    for symbol in symbols:
        try:
            user_trades = await client.get_user_trades(symbol, limit=100)
            logger.info("[%s] Trade backfill: fetched %d trades", symbol, len(user_trades))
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
            if closed_at < float(start_ts or 0.0):
                continue
            outcome = "tp" if realized_pnl > 0 else "sl"
            logger.info("[%s] Trade backfill: found trade id=%s pnl=%.4f outcome=%s", symbol, signal_id, realized_pnl, outcome)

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
                exit_reason_cn="历史补账",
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
        leverage: int = DEFAULT_LEVERAGE,
        max_notional_usd: float = 1200.0,
        risk_usd: float = 20.0,
        state_writer: Optional[StateWriter] = None,
        risk_manager: Optional[RiskManager] = None,
    ) -> None:
        self.symbol = symbol
        self.trader = trader
        self.client = binance_client
        self.dry_run = dry_run
        self.leverage = leverage
        self.max_notional_usd = max_notional_usd
        self.risk_usd = risk_usd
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
            exit_reason_cn="断线同步",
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
                if str(o.get("type", o.get("orderType", ""))).upper() in {"STOP_MARKET", "TAKE_PROFIT_MARKET"}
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
        elif evt.event == EventType.CLOSE_MAX_RR:
            await self._handle_harvest_reduce(evt)
        elif evt.event in (
            EventType.CLOSE_STOP,
            EventType.CLOSE_TRAIL,
            EventType.CLOSE_TIMEOUT,
            EventType.CLOSE_BTC_REVERSAL,
        ):
            await self._handle_close(evt)
        elif evt.event == EventType.REDUCE_BTC_REVERSAL:
            await self._handle_reduce(evt)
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

        # [GUARD] 反向持仓自动平仓：开新仓前如有反向仓位，先平掉
        if not self.dry_run:
            try:
                existing_pos = await self.client.get_position(self.symbol)
                if existing_pos:
                    existing_amt = float(existing_pos.get("positionAmt", 0) or 0)
                    if abs(existing_amt) > 1e-12:
                        existing_side = "LONG" if existing_amt > 0 else "SHORT"
                        new_side = evt.side.value
                        if existing_side != new_side:
                            # 先平掉反向仓位
                            close_side = "SELL" if existing_side == "LONG" else "BUY"
                            close_position_side = existing_side
                            close_qty = abs(existing_amt)
                            self._logger.warning(
                                "[%s] REVERSE_CLOSE: Closing %s (qty=%.6f) before opening %s",
                                self.symbol, existing_side, close_qty, new_side,
                            )
                            try:
                                await self.client.cancel_all_orders(self.symbol)
                            except Exception as e:
                                self._logger.warning("[%s] cancel_all before reverse close: %s", self.symbol, e)
                            close_order = await self.client.place_market_order(
                                self.symbol, close_side, close_qty,
                                position_side=existing_side,
                            )
                            if close_order.error:
                                self._logger.error(
                                    "[%s] REVERSE_CLOSE failed: %s, aborting new open",
                                    self.symbol, close_order.error,
                                )
                                self.state.position_open = False
                                return
                            self._logger.info(
                                "[%s] REVERSE_CLOSE done: closed %s qty=%.6f, now opening %s",
                                self.symbol, existing_side, close_qty, new_side,
                            )
                            # 记录这笔平仓交易
                            if self.state_writer:
                                entry_price = float(existing_pos.get("entryPrice", 0) or 0)
                                upnl = float(existing_pos.get("unRealizedProfit", 0) or 0)
                                from dashboard.state import TradeRecord
                                trade = TradeRecord(
                                    signal_id=f"reverse_{self.symbol}_{int(time.time())}",
                                    symbol=self.symbol,
                                    side="BUY" if existing_side == "LONG" else "SELL",
                                    entry_price=entry_price,
                                    exit_price=float(self.state.last_price or evt.entry_price),
                                    quantity=close_qty,
                                    pnl_usd=upnl,
                                    outcome="tp" if upnl >= 0 else "sl",
                                    opened_at=time.time() - 3600,
                                    closed_at=time.time(),
                                    omega_at_entry=0.0,
                                    signal_type="V5_REVERSE",
                                )
                                self.state_writer.record_trade(trade)
                                self.state_writer.flush()
            except Exception as e:
                self._logger.warning("[%s] Failed to check/close existing position: %s", self.symbol, e)

        if self.dry_run:
            self._logger.info(
                "[%s] DRY RUN: Would open %s @ %.8f (SL=%.8f)",
                self.symbol,
                evt.side,
                evt.entry_price,
                evt.stop_loss,
            )
            return
        
        # [Dynamic-Gearbox] 计算动态杠杆
        signal_strength = self.trader._cur_omega
        from engine.alpha_override import BTCDirectionManager
        btc_dir = BTCDirectionManager.get_position()
        direction_to_btc = evt.side.value  # LONG or SHORT
        
        self.leverage = self.calculate_leverage(signal_strength, direction_to_btc)
        
        # Set leverage on exchange
        try:
            await self.client.set_leverage(self.symbol, self.leverage)
            self._logger.info(f"[{self.symbol}] Leverage set to {self.leverage}x (tier={self.trader.signal_tier})")
        except Exception as e:
            self._logger.warning(f"[{self.symbol}] set_leverage failed: {e}, using default")

        # Calculate position size based on risk
        try:
            balance = await self.client.get_usdt_balance()
            risk_usd = float(self.risk_usd or 0.0)
            if risk_usd <= 0:
                self._logger.error("[%s] Invalid risk_usd=%.2f, not opening", self.symbol, risk_usd)
                return

            # Alpha Override 风险惩罚：按比例缩减 risk_usd
            base_risk_pct = getattr(self.trader, "risk_pct", 0.0) or 0.0
            evt_risk_pct = float(getattr(evt, "position_risk_pct", 0.0) or 0.0)
            if base_risk_pct > 0 and evt_risk_pct > 0 and evt_risk_pct < base_risk_pct:
                scale = evt_risk_pct / base_risk_pct
                original_risk = risk_usd
                risk_usd = risk_usd * scale
                self._logger.warning(
                    "[%s] Alpha Override risk penalty: $%.2f -> $%.2f (scale=%.2f, risk_pct %.4f->%.4f)",
                    self.symbol, original_risk, risk_usd, scale, base_risk_pct, evt_risk_pct,
                )

            self._logger.info("[%s] Using risk: $%.2f USD", self.symbol, risk_usd)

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

            # Margin cap: 确保实际保证金不超过 $30
            MARGIN_CAP = 30.0  # 最大保证金 $30
            if evt.entry_price > 0 and self.leverage > 0:
                margin_cap_qty = MARGIN_CAP * self.leverage / float(evt.entry_price)
                if quantity > margin_cap_qty:
                    self._logger.info(
                        "[%s] Position size capped by margin_cap=$%.2f: qty %.6f -> %.6f (leverage=%dx, margin would be $%.2f)",
                        self.symbol,
                        MARGIN_CAP,
                        quantity,
                        margin_cap_qty,
                        self.leverage,
                        quantity * evt.entry_price / self.leverage,
                    )
                    quantity = margin_cap_qty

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

            # Zero-Liquidation 预挂止损单 (80%保证金亏损线)
            if hasattr(evt, 'zero_liquidation_sl') and evt.zero_liquidation_sl > 0:
                zl_sl_price = float(evt.zero_liquidation_sl)
                zl_sl_side = "SELL" if evt.side.value == "LONG" else "BUY"
                try:
                    zl_order = await self.client.place_stop_market_order(
                        symbol=self.symbol,
                        side=zl_sl_side,
                        quantity=sl_qty,
                        stop_price=zl_sl_price,
                        position_side=position_side,
                    )
                    if zl_order.error:
                        self._logger.warning(
                            "[%s] Zero-Liquidation STOP failed: %s", self.symbol, zl_order.error
                        )
                    else:
                        self._logger.warning(
                            "[%s] ZERO_LIQUIDATION STOP placed: id=%s stop=%.8f (80%% margin loss)",
                            self.symbol,
                            zl_order.order_id,
                            zl_sl_price,
                        )
                except Exception as e:
                    self._logger.warning("[%s] Zero-Liquidation STOP exception: %s", self.symbol, e)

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
                    reject_reason="",
                    signal_tier=self.trader.signal_tier  # Dynamic-Gearbox tier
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
            exit_reason_cn = "止盈平仓" if evt.event.value == "CLOSE_MAX_RR" else "追踪止损" if evt.event.value == "CLOSE_TRAIL" else "止损平仓" if evt.event.value in {"CLOSE_STOP", "CLOSE_TIMEOUT"} else "BTC反转全平" if evt.event.value == "CLOSE_BTC_REVERSAL" else "平仓"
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
                signal_type="V5",
                exit_reason_cn=exit_reason_cn,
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
                if self.state_writer:
                    try:
                        await asyncio.sleep(1.5)
                        lookback_s = float(os.environ.get("TRADE_SYNC_LOOKBACK_SEC", "3600") or 3600)
                        now_ts = time.time()
                        start_ts = max(float(self.state_writer._state.system_start_time or 0.0), now_ts - lookback_s)
                        added = await _backfill_trade_history_from_exchange(
                            self.state_writer,
                            self.client,
                            [self.symbol],
                            start_ts,
                        )
                        if added > 0:
                            reason_cn = "止盈平仓" if evt.event.value == "CLOSE_MAX_RR" else "追踪止损" if evt.event.value == "CLOSE_TRAIL" else "止损平仓" if evt.event.value in {"CLOSE_STOP", "CLOSE_TIMEOUT"} else "BTC反转全平" if evt.event.value == "CLOSE_BTC_REVERSAL" else "平仓"
                            for t in reversed(self.state_writer._state.trades):
                                if t.symbol != self.symbol:
                                    continue
                                if float(t.closed_at or 0.0) < now_ts - 120:
                                    break
                                if not str(getattr(t, "exit_reason_cn", "") or "").strip() or str(getattr(t, "exit_reason_cn", "") or "") == "历史补账":
                                    t.exit_reason_cn = reason_cn
                            self.state_writer.flush()
                            self._logger.info("[%s] Trade sync after close: %d trades added", self.symbol, added)
                    except Exception as e:
                        self._logger.warning("[%s] Trade sync after close failed: %s", self.symbol, e)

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

    async def _handle_harvest_reduce(self, evt: TradeEvent) -> None:
        """Handle CLOSE_MAX_RR: reduce 80% of position, keep 20% with locked stop."""
        HARVEST_RATIO = 0.80
        self._logger.warning(
            "[%s] HARVEST: MAX_RR reached (best_r=%.2f), reducing %.0f%% of position",
            self.symbol, float(getattr(evt, "best_r", 0.0) or 0.0), HARVEST_RATIO * 100,
        )

        if self.dry_run:
            self._logger.info(
                "[%s] DRY RUN: Would harvest reduce %.0f%% (reason=%s, R=%.2f)",
                self.symbol, HARVEST_RATIO * 100, evt.event.value, evt.pnl_r,
            )
            return

        try:
            # Cancel existing orders
            try:
                await self.client.cancel_all_orders(self.symbol)
            except Exception:
                pass

            order = await self.client.reduce_position(self.symbol, reduce_ratio=HARVEST_RATIO)
            if order and order.error:
                self._logger.error("[%s] Harvest reduce failed: %s", self.symbol, order.error)
                return

            # Record trade via exchange backfill
            if self.state_writer:
                try:
                    await asyncio.sleep(1.5)
                    lookback_s = float(os.environ.get("TRADE_SYNC_LOOKBACK_SEC", "3600") or 3600)
                    now_ts = time.time()
                    start_ts = max(float(self.state_writer._state.system_start_time or 0.0), now_ts - lookback_s)
                    added = await _backfill_trade_history_from_exchange(
                        self.state_writer, self.client, [self.symbol], start_ts,
                    )
                    if added > 0:
                        for t in reversed(self.state_writer._state.trades):
                            if t.symbol != self.symbol:
                                continue
                            if float(t.closed_at or 0.0) < now_ts - 120:
                                break
                            if not str(getattr(t, "exit_reason_cn", "") or "").strip() or str(getattr(t, "exit_reason_cn", "") or "") == "历史补账":
                                t.exit_reason_cn = "MAX_RR减仓80%"
                        self.state_writer.flush()
                except Exception as e:
                    self._logger.warning("[%s] Harvest trade sync failed: %s", self.symbol, e)

            # Update stop-loss for remaining 20% position
            pos = await self.client.get_position(self.symbol)
            amt = float(pos.get("positionAmt", 0) or 0.0) if pos else 0.0
            if abs(amt) > 1e-12:
                position_side = str(pos.get("positionSide", "BOTH") or "BOTH").upper()
                sl_side = "SELL" if amt > 0 else "BUY"
                # Use the stop_loss from the event (already set by trader engine to max_rr - 1.0R)
                stop_price = float(getattr(evt, "stop_loss", 0.0) or 0.0)
                if stop_price > 0:
                    try:
                        sl_order = await self.client.place_stop_market_order(
                            symbol=self.symbol,
                            side=sl_side,
                            quantity=abs(amt),
                            stop_price=stop_price,
                            position_side=position_side,
                        )
                        if sl_order.error:
                            self._logger.warning("[%s] Harvest SL placement failed: %s", self.symbol, sl_order.error)
                        else:
                            self._logger.info("[%s] Harvest: 20%% position SL set at %.4f", self.symbol, stop_price)
                    except Exception as e:
                        self._logger.warning("[%s] Harvest SL placement failed: %s", self.symbol, e)
                self.state.position_open = True  # 20% still open
            else:
                self.state.position_open = False

            self._logger.info("[%s] Harvest complete: reduced 80%%, remaining qty=%.6f", self.symbol, abs(amt))
        except Exception as e:
            self._logger.error("[%s] Failed to handle harvest reduce: %s", self.symbol, e)

    async def _handle_reduce(self, evt: TradeEvent) -> None:
        ratio = float(getattr(evt, "close_ratio", 0.0) or 0.0)
        ratio = max(0.0, min(1.0, ratio))
        if ratio <= 0:
            return
        if self.dry_run:
            self._logger.info(
                "[%s] DRY RUN: Would reduce %.0f%% (reason=%s)",
                self.symbol,
                ratio * 100.0,
                evt.event.value,
            )
            return

        try:
            self._logger.info(
                "[%s] LIVE: Reducing %.0f%% (reason=%s close=%.8f stop=%.8f)",
                self.symbol,
                ratio * 100.0,
                evt.event.value,
                float(getattr(evt, "close_price", 0.0) or 0.0),
                float(getattr(evt, "stop_loss", 0.0) or 0.0),
            )
            try:
                await self.client.cancel_all_orders(self.symbol)
            except Exception:
                pass

            order = await self.client.reduce_position(self.symbol, reduce_ratio=ratio)
            if order and order.error:
                self._logger.error("[%s] Reduce failed: %s", self.symbol, order.error)
                return

            if self.state_writer:
                try:
                    await asyncio.sleep(1.0)
                    now_ts = time.time()
                    start_ts = max(float(self.state_writer._state.system_start_time or 0.0), now_ts - 600.0)
                    added = await _backfill_trade_history_from_exchange(
                        self.state_writer,
                        self.client,
                        [self.symbol],
                        start_ts,
                    )
                    if added > 0:
                        for t in reversed(self.state_writer._state.trades):
                            if t.symbol != self.symbol:
                                continue
                            if float(t.closed_at or 0.0) < now_ts - 120:
                                break
                            if not str(getattr(t, "exit_reason_cn", "") or "").strip() or str(getattr(t, "exit_reason_cn", "") or "") == "历史补账":
                                t.exit_reason_cn = "BTC反转减仓"
                        self.state_writer.flush()
                except Exception as e:
                    self._logger.warning("[%s] Reduce trade sync failed: %s", self.symbol, e)

            pos = await self.client.get_position(self.symbol)
            amt = float(pos.get("positionAmt", 0) or 0.0) if pos else 0.0
            self.state.position_open = abs(amt) > 1e-12
            if pos and self.state.position_open:
                self.state.entry_price = float(pos.get("entryPrice", self.state.entry_price) or self.state.entry_price)
                self.state.unrealized_pnl = float(pos.get("unRealizedProfit", 0) or 0.0)
                try:
                    sl_side = "SELL" if evt.side and evt.side.value == "LONG" else "BUY"
                    position_side = evt.side.value if evt.side else str(pos.get("positionSide", "BOTH") or "BOTH")
                    sl_qty = abs(amt)
                    if sl_qty > 0 and float(getattr(evt, "stop_loss", 0.0) or 0.0) > 0:
                        sl_order = await self.client.place_stop_market_order(
                            symbol=self.symbol,
                            side=sl_side,
                            quantity=sl_qty,
                            stop_price=float(getattr(evt, "stop_loss", 0.0) or 0.0),
                            position_side=position_side,
                        )
                        if sl_order.error:
                            self._logger.warning("[%s] Reduce SL placement failed: %s", self.symbol, sl_order.error)
                except Exception as e:
                    self._logger.warning("[%s] Reduce SL placement failed: %s", self.symbol, e)

            if self.risk_manager:
                pr = self.risk_manager.get_position_risk(self.symbol)
                if pr:
                    self.risk_manager.remove_position(self.symbol)
                    remaining = max(0.0, 1.0 - ratio)
                    self.risk_manager.add_position(
                        PositionRisk(
                            symbol=pr.symbol,
                            risk_usd=float(pr.risk_usd) * remaining,
                            position_size=float(pr.position_size) * remaining,
                            entry_price=float(pr.entry_price),
                            stop_loss=float(pr.stop_loss),
                            leverage=int(pr.leverage),
                        )
                    )
        except Exception as e:
            self._logger.error("[%s] Failed to reduce position: %s", self.symbol, e)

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
            # Zero-Liquidation 状态
            "max_margin_loss_ratio": trader_state.get("max_margin_loss_ratio", 0.8),
            "position_margin_loss_pct": pos.get("margin_loss_pct", 0) if pos else 0,
            # 回撤熔断状态
            "position_drawdown_distance_r": pos.get("drawdown_distance_r", 0) if pos else 0,
            # Dynamic-Gearbox
            "signal_tier": self.trader.signal_tier,
            "leverage": self.leverage,
        }

    def calculate_leverage(self, signal_strength: float, direction_to_btc: str) -> int:
        """[Dynamic-Gearbox V6] 动态变速箱 - 强制 ATR 降权"""
        from engine.alpha_override import BTCDirectionManager

        btc_direction = BTCDirectionManager.get_position()

        # Tier 基础倍数
        if signal_strength >= 2.0 and direction_to_btc == btc_direction:
            self.trader.signal_tier = "S"
            base_leverage = 60
        elif signal_strength >= 1.0:
            self.trader.signal_tier = "A"
            base_leverage = 50 if btc_direction == "NONE" else 45
        else:
            self.trader.signal_tier = "B"
            base_leverage = 30

        # [ATR 降权因子] 确保12倍ATR波动不爆仓
        # leverage = base * (0.015 / current_atr_percent)
        ATR降权阈值 = 0.00125  # 0.0125 / 10 = 1.25% ATR波动阈值
        current_atr = self.trader._cur_atr
        price = self.state.last_price
        atr_factor = 1.0

        if current_atr > 0 and price > 0:
            current_atr_percent = current_atr / price
            # 12倍ATR的波动 = 12 * atr_percent，如果 > 1.25% 则降权
            if current_atr_percent > ATR降权阈值:
                atr_factor = ATR降权阈值 / current_atr_percent
                atr_factor = max(0.5, min(atr_factor, 1.0))
                final_leverage = int(base_leverage * atr_factor)
            else:
                final_leverage = base_leverage
        else:
            final_leverage = base_leverage

        # 物理熔断硬限制
        final_leverage = max(10, min(final_leverage, 60))

        # [P1] 杠杆熔断：添加上限约束
        is_high_confidence = (
            signal_strength >= SIGNAL_STRENGTH_THRESHOLD
            and self.trader._cur_omega / max(getattr(self.trader, '_omega_mean', 0.1) or 0.1, 0.1) >= RELATIVE_STRENGTH_THRESHOLD
        )
        max_allowed = HIGH_CONFIDENCE_MAX_LEVERAGE if is_high_confidence else DEFAULT_MAX_LEVERAGE
        final_leverage = min(final_leverage, max_allowed)
        if is_high_confidence:
            self.trader.signal_tier = "S+"
            logger.info("[%s] HIGH CONFIDENCE SIGNAL! Leverage capped at %dx", self.symbol, max_allowed)

        self.leverage = final_leverage

        logger.info(
            f"[{self.symbol}] LEVERAGE_LOG: Base={base_leverage}x, ATR_Factor={atr_factor:.3f}, Final={final_leverage}x, Tier={self.trader.signal_tier}"
        )
        return final_leverage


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
    max_notional_usd: float = 600.0,
    risk_usd: float = 20.0,
    no_backfill: bool = False,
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
    logger.info("Risk per trade: $%.2f", risk_usd)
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
                risk_usd=risk_usd,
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
                lookback_sec = float(os.environ.get("TRADE_HISTORY_LOOKBACK_SEC", str(86400 * 7)) or (86400 * 7))
                start_ts = float(state_writer._state.system_start_time or now_ts)
                start_ts = min(start_ts, now_ts - lookback_sec)
                backfilled = await _backfill_trade_history_from_exchange(
                    state_writer,
                    client,
                    backfill_symbols,
                    start_ts,
                )
                last_exchange_backfill_ts = now_ts
                logger.info(
                    "Exchange trade backfill completed (%s): %d completed trades added",
                    reason,
                    backfilled,
                )
                logger.info(
                    "Exchange trade backfill state: trades=%d signals=%d",
                    len(state_writer._state.trades),
                    len(state_writer._state.signals),
                )
                if backfilled > 0:
                    state_writer.flush()
                    logger.info("Flush called after backfill, verifying trades: %d", len(state_writer._state.trades))
            except Exception as e:
                logger.warning("Exchange trade backfill failed (%s): %s", reason, e)

        if not no_backfill:
            await _run_exchange_trade_backfill("startup")
        else:
            logger.info("Skipping startup backfill (--no-backfill)")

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

        # Start heartbeat task FIRST (runs in background while we do stability check)
        heartbeat_interval_s = float(os.environ.get("HEARTBEAT_INTERVAL_S", str(HEARTBEAT_INTERVAL_S)) or HEARTBEAT_INTERVAL_S)
        heartbeat_task = asyncio.create_task(
            _v5_heartbeat_loop(
                agents,
                heartbeat_interval_s,
                state_writer,
                dry_run,
                client,
                bool(api_key and api_secret),
            )
        )
         
        # Initial state flush before starting stability check
        logger.info("[StateStability] Pre-flush check...")
        state_writer.flush()
        logger.info("[StateStability] Pre-flush complete")
         
        stability_enabled = str(os.environ.get("STATE_STABILITY_ENABLED", "1") or "1").strip().lower() not in {"0", "false", "no", "off"}
        state_json_exists = (DASHBOARD_STATE_DIR / "state.json").exists()
        logger.info("[StateStability] state.json exists: %s", state_json_exists)
        if not state_json_exists:
            stability_enabled = False
            logger.info("[StateStability] Skipping - no existing state.json")
        stability_sec = int(float(os.environ.get("STATE_STABILITY_SEC", "60") or 60))
        stability_interval_sec = int(float(os.environ.get("STATE_STABILITY_INTERVAL_SEC", "10") or 10))
        stability_warmup_sec = float(os.environ.get("STATE_STABILITY_WARMUP_SEC", "5") or 5)

        if stability_enabled and stability_sec > 0:
            await asyncio.sleep(stability_warmup_sec)
            logger.info("=" * 60)
            logger.info(
                "[StateStability] 开始状态落盘自检 (%ds, interval=%ds)...",
                stability_sec,
                stability_interval_sec,
            )
            stability_result = await asyncio.to_thread(
                verify_state_stability,
                duration_sec=stability_sec,
                check_interval_sec=stability_interval_sec,
            )
            if not stability_result["stable"]:
                logger.error("[StateStability] ❌ 自检失败! 状态落盘不稳定，实盘不安全")
                logger.error("请检查 state.json 写入是否有问题，然后重试")
                if heartbeat_task:
                    heartbeat_task.cancel()
                    try:
                        await heartbeat_task
                    except asyncio.CancelledError:
                        pass
                return
            logger.info("[StateStability] ✅ 自检通过! 状态落盘稳定，可以继续")
        else:
            logger.info("[StateStability] 已跳过状态落盘自检 (STATE_STABILITY_ENABLED=%s, STATE_STABILITY_SEC=%s)", os.environ.get("STATE_STABILITY_ENABLED", "1"), os.environ.get("STATE_STABILITY_SEC", "60"))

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
                try:
                    await ws_manager.stop()
                except asyncio.CancelledError:
                    pass
            logger.info("V5 Trading system stopped.")


async def _v5_heartbeat_loop(
    agents: dict[str, V5TradingAgent],
    interval: float,
    state_writer: StateWriter,
    dry_run: bool = True,
    client: BinanceClient | None = None,
    private_api_enabled: bool = False,
) -> None:
    """Heartbeat for V5 system."""
    last_review_date = None
    initial_balance_saved = bool(getattr(state_writer._state.balance, "initial_balance", 0) or 0)
    last_ticker_sync_ts = 0.0
    ticker_sync_interval_s = float(os.environ.get("TICKER_SYNC_INTERVAL_S", "30") or 30)
    cached_ticker_24h: dict[str, dict[str, float]] = {}
    last_account_sync_ts = 0.0
    account_sync_interval_s = float(os.environ.get("ACCOUNT_SYNC_INTERVAL_S", "30") or 30)
    cached_account_info: dict[str, Any] | None = None
    last_position_sync_ts = 0.0
    position_sync_interval_s = float(os.environ.get("POSITION_SYNC_INTERVAL_S", "30") or 30)
    cached_positions: dict[str, dict[str, Any] | None] = {}
    last_recovery_init_ts = 0.0
    recovery_init_interval_s = 120.0
    recovery_init_batch_size = 2
    recovery_init_pace_s = 0.5
    last_event_signature = ""
    last_periodic_backfill_ts = 0.0
    periodic_backfill_interval_s = float(os.environ.get("EXCHANGE_BACKFILL_INTERVAL_S", "120") or 120)
    while True:
        try:
            await asyncio.sleep(interval)
        except asyncio.CancelledError:
            logger.warning("Heartbeat cancelled, exiting...")
            break
        try:
            logger.info("-" * 40)
            logger.info("V5 HEARTBEAT @ %s UTC", time.strftime("%H:%M:%S", time.gmtime()))

            if not hasattr(_v5_heartbeat_loop, "_heartbeat_count"):
                _v5_heartbeat_loop._heartbeat_count = 0
            _v5_heartbeat_loop._heartbeat_count += 1
            if _v5_heartbeat_loop._heartbeat_count % 6 == 0:
                for agent in agents.values():
                    if hasattr(agent.trader, "_desync_fix_count"):
                        agent.trader._desync_fix_count.clear()

            now_ts = time.time()
            trade_totals: dict[str, int] = {}
            trade_wins: dict[str, int] = {}
            for t in list(getattr(state_writer._state, "trades", []) or []):
                sym = str(getattr(t, "symbol", "") or "")
                if not sym:
                    continue
                trade_totals[sym] = trade_totals.get(sym, 0) + 1
                if str(getattr(t, "outcome", "") or "").lower() == "tp":
                    trade_wins[sym] = trade_wins.get(sym, 0) + 1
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

            if (
                client
                and not dry_run
                and (now_ts - last_periodic_backfill_ts) >= periodic_backfill_interval_s
            ):
                try:
                    lookback_sec = float(os.environ.get("TRADE_HISTORY_LOOKBACK_SEC", str(86400 * 7)) or (86400 * 7))
                    start_ts = float(state_writer._state.system_start_time or now_ts)
                    start_ts = min(start_ts, now_ts - lookback_sec)
                    prioritized: list[str] = []
                    persisted_agents = state_writer._state.agents
                    active_symbols = list(agents.keys())
                    for sym in active_symbols:
                        snap = persisted_agents.get(sym)
                        if snap and snap.position_open and sym not in prioritized:
                            prioritized.append(sym)
                    for trade in reversed(state_writer._state.trades):
                        sym = trade.symbol
                        if sym in agents and sym not in prioritized:
                            prioritized.append(sym)
                        if len(prioritized) >= 6:
                            break
                    for sym in active_symbols:
                        if sym not in prioritized:
                            prioritized.append(sym)
                        if len(prioritized) >= 6:
                            break
                    backfill_symbols = prioritized[:6]
                    backfilled = await _backfill_trade_history_from_exchange(
                        state_writer,
                        client,
                        backfill_symbols,
                        start_ts,
                    )
                    if backfilled > 0:
                        state_writer.flush()
                    last_periodic_backfill_ts = now_ts
                except Exception as e:
                    logger.warning("Exchange trade backfill failed (periodic): %s", e)
                    last_periodic_backfill_ts = now_ts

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

            if client and private_api_enabled:
                try:
                    if cached_account_info is None or now_ts - last_account_sync_ts >= account_sync_interval_s:
                        cached_account_info = await client.get_account_info()
                        last_account_sync_ts = now_ts
                    account_info = cached_account_info or {}
                    wallet_balance = float(account_info.get("totalWalletBalance", 0))
                    margin_balance = float(account_info.get("totalMarginBalance", 0))
                    total_balance = wallet_balance  # Use wallet balance for display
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
            
            # Update BTC direction and position for Alpha Override system
            btc_agent = agents.get("BTCUSDT")
            if btc_agent:
                try:
                    btc_status = btc_agent.get_status()
                    btc_v5_state = btc_status.get("v5_state", {})
                    btc_indicators = btc_v5_state.get("indicators", {})
                    btc_omega = float(btc_indicators.get("omega", 0.0) or 0.0)
                    btc_price = float(btc_status.get("last_price", 0.0) or 0.0)
                    
                    # Get BTC position for Master Trend (从交易员状态 + Dashboard状态双重确认)
                    trader_position_side = btc_status.get("position_side", "NONE")
                    # 如果交易员状态丢失，从Dashboard状态(state_writer)读取实际持仓
                    if trader_position_side == "NONE":
                        btc_state_writer = state_writer._state.agents.get("BTCUSDT") if state_writer and hasattr(state_writer, '_state') else None
                        if btc_state_writer:
                            state_position_open = getattr(btc_state_writer, 'position_open', False)
                            state_position_side = getattr(btc_state_writer, 'position_side', "NONE")
                            logger.info(f"[BTC Position Debug] trader=NONE, state_writer: open={state_position_open}, side={state_position_side}")
                            if state_position_open:
                                trader_position_side = state_position_side
                    btc_position_side = trader_position_side
                    
                    # Update BTC position for Alpha Override
                    BTCDirectionManager.update_position(btc_position_side)
                    
                    # Get BTC 4H high/low from trader state
                    btc_trader = btc_agent.trader
                    btc_h_max = btc_trader._cur_h_max_4h if hasattr(btc_trader, "_cur_h_max_4h") else 0.0
                    btc_l_min = btc_trader._cur_l_min_4h if hasattr(btc_trader, "_cur_l_min_4h") else 0.0
                    btc_ema_200 = btc_trader._ema_200 if hasattr(btc_trader, "_ema_200") and btc_trader._ema_200 > 0 else 0.0
                    btc_ema_50 = btc_trader._ema_50 if hasattr(btc_trader, "_ema_50") and btc_trader._ema_50 > 0 else 0.0
                    
                    BTCDirectionManager.update(
                        omega=btc_omega,
                        price=btc_price,
                        h_max_4h=btc_h_max,
                        l_min_4h=btc_l_min,
                        ema_200=btc_ema_200,
                        ema_50=btc_ema_50,
                        timestamp=time.time()
                    )
                    
                    # Get BTC Master Trend for logging
                    btc_master = BTCDirectionManager.get_master_direction()
                    trend_bias = BTCDirectionManager.get_trend_bias()
                    logger.info(f"[BTC Master Trend] {btc_master} | Trend: {trend_bias} (EMA50={btc_ema_50:.2f}, EMA200={btc_ema_200:.2f}, omega={btc_omega:.2f})")
                except Exception as e:
                    logger.warning("[BTC Direction] Update failed: %s", e)
            
            for sym, agent in agents.items():
                try:
                    status = agent.get_status()
                    default_leverage = getattr(agent, "leverage", DEFAULT_LEVERAGE)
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
                    exchange_leverage = None
                    exchange_update_time = 0.0
                    if client and private_api_enabled:
                        pos = exchange_positions.get(sym)
                        if pos:
                            amt = float(pos.get("positionAmt", 0) or 0)
                            exchange_position_open = amt != 0
                            exchange_position_side = "BUY" if amt > 0 else "SELL"
                            exchange_position_qty = abs(amt)
                            exchange_entry_price = float(pos.get("entryPrice", 0) or 0)
                            exchange_upnl = float(pos.get("unRealizedProfit", 0) or 0)
                            exchange_leverage = int(pos.get("leverage", 0) or 0)
                            exchange_update_time = float(pos.get("updateTime", 0) or 0)
                        else:
                            exchange_position_open = False

                    if exchange_position_open is False and status.get("position_open"):
                        if sym not in agent.trader._desync_fix_count:
                            agent.trader._desync_fix_count = {}
                        if agent.trader._desync_fix_count.get(sym, 0) < 3:
                            logger.warning(
                                "[%s] Position desync detected: internal=OPEN exchange=NONE. Forcing flatten.",
                                sym,
                            )
                            try:
                                agent.trader.force_flatten()
                                agent.trader._desync_fix_count[sym] = agent.trader._desync_fix_count.get(sym, 0) + 1
                            except Exception as e:
                                logger.warning("[%s] force_flatten failed: %s", sym, e)
                            status["position_open"] = False
                            status["position_side"] = "NONE"
                            status["position_pnl"] = 0.0
                        else:
                            logger.warning("[%s] Desync already fixed %d times, skipping", sym, agent.trader._desync_fix_count.get(sym, 0))

                    if exchange_position_open:
                        status["position_open"] = True
                        status["position_side"] = exchange_position_side or status.get("position_side")
                        status["position_pnl"] = exchange_upnl if exchange_upnl is not None else status.get("position_pnl")
                    if not status.get("position_open"):
                        status["position_side"] = "NONE"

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
                    # 优先使用交易所实际杠杆，其次使用agent动态计算的杠杆，最后使用默认值
                    agent_leverage = exchange_leverage if exchange_leverage and exchange_leverage > 0 else (agent.leverage if agent.leverage and agent.leverage > 0 else default_leverage)
                    if status["position_open"] and position:
                        position_sl = float(position.get("stop_loss", 0.0) or 0.0)
                        entry_price = exchange_entry_price if exchange_entry_price and exchange_entry_price > 0 else float(position.get("entry_price", 0.0) or 0.0)
                        qty = exchange_position_qty if exchange_position_qty and exchange_position_qty > 0 else float(position.get("entry_qty", 0.0) or 0.0)
                        if entry_price > 0 and qty > 0:
                            notional_value = abs(entry_price * qty)
                            margin_used = notional_value / agent_leverage

                    position_side = str(status.get("position_side", "NONE") or "NONE").upper()
                    if position_side == "LONG":
                        position_side = "BUY"
                    elif position_side == "SHORT":
                        position_side = "SELL"

                    streak = _get_symbol_streak(sym)
                    consecutive_sl = int(streak.get("consecutive_sl", 0) or 0)
                    cooldown_active = time.time() < float(streak.get("cooldown_until_ts", 0.0) or 0.0)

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
                        position_side=position_side,
                        position_entry=exchange_entry_price or float(position.get("entry_price", 0.0) or 0.0),
                        position_qty=exchange_position_qty or float(position.get("entry_qty", 0.0) or 0.0),
                        position_pnl=status["position_pnl"],
                        position_sl=position_sl,
                        leverage=agent_leverage,
                        margin_used=margin_used,
                        last_signal="V5",
                        v5_state=_ensure_entry_time(status.get("v5_state", {}), exchange_update_time),
                        cooldown_active=cooldown_active,
                        consecutive_sl=consecutive_sl,
                        total_trades=int(trade_totals.get(sym, 0) or 0),
                        winning_trades=int(trade_wins.get(sym, 0) or 0),
                        timestamp=time.time(),
                    )
                    state_writer.update_agent(snap)
                except Exception as e:
                    logger.exception("[%s] Heartbeat snapshot failed: %s", sym, e)

            state_writer._state.agents = {
                sym: snap for sym, snap in state_writer._state.agents.items() if sym in active_symbols
            }
            if state_writer._state.balance.total_balance > 0 and state_writer._state.agents:
                total_balance = float(state_writer._state.balance.total_balance or 0.0)
                alloc_symbols = list(state_writer._state.agents.keys())
                per_symbol = total_balance / max(1, len(alloc_symbols))
                state_writer._state.allocations = {}
                for sym in alloc_symbols:
                    snap = state_writer._state.agents.get(sym)
                    used_usd = float(getattr(snap, "margin_used", 0.0) or 0.0) if snap else 0.0
                    leverage = float(getattr(snap, "leverage", 0) or 0) if snap else 0.0
                    state_writer._state.allocations[sym] = FundAllocation(
                        symbol=sym,
                        weight=1.0 / max(1, len(alloc_symbols)),
                        allocated_usd=per_symbol,
                        used_usd=used_usd,
                        available_usd=max(0.0, per_symbol - used_usd),
                        max_position_usd=per_symbol * (leverage if leverage > 0 else DEFAULT_LEVERAGE),
                    )
                state_writer._state.allocation_mode = "equal"

            current_date = time.strftime("%Y-%m-%d", time.gmtime())
            if current_date != last_review_date:
                try:
                    logger.info("Generating daily review for %s...", current_date)
                    _generate_daily_review(state_writer._state, current_date)
                except Exception as e:
                    logger.warning("Daily review failed: %s", e)
                finally:
                    last_review_date = current_date

        except Exception as e:
            logger.exception("Heartbeat loop failed: %s", e)
        finally:
            try:
                state_writer._state.dry_run = dry_run
                state_writer.flush()
            except Exception as e:
                logger.error("State flush failed: %s", e)
            logger.info("-" * 40)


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
    state.pending_suggestions = list(suggestions)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="V5 Trading System")
    parser.add_argument(
        "--reset",
        action="store_true",
        help="Clear local dashboard/trade history state and restart tracking from now",
    )
    parser.add_argument(
        "--flatten-all",
        action="store_true",
        help="Cancel all open orders and close all open positions on the exchange before starting (DANGEROUS)",
    )
    parser.add_argument(
        "--flatten-only",
        action="store_true",
        help="With --flatten-all, exit after flattening the exchange account",
    )
    parser.add_argument(
        "--symbols",
        nargs="+",
        default=DEFAULT_SYMBOLS,
        help="Trading symbols (default: BTC ETH SOL BNB XRP DOGE)",
    )
    env_live = str(os.environ.get("LIVE_TRADING", "") or "").strip().lower() in {"1", "true", "yes", "y", "on"}
    parser.add_argument(
        "--live",
        action="store_true",
        default=env_live,
        help="Enable live trading (default: dry run; or set LIVE_TRADING=true in env)",
    )
    parser.add_argument(
        "--no-backfill",
        action="store_true",
        default=False,
        help="Skip exchange trade history backfill on startup",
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
        default=float(os.environ.get("MAX_NOTIONAL_USD_PER_TRADE", "1200") or 1200),
        help="Max notional per trade in USDT (default: 1200; or set MAX_NOTIONAL_USD_PER_TRADE)",
    )
    parser.add_argument(
        "--risk-usd",
        type=float,
        default=float(os.environ.get("RISK_USD_PER_TRADE", "20") or 20),
        help="Fixed risk per trade in USDT (default: 20; or set RISK_USD_PER_TRADE)",
    )
    return parser.parse_args()


async def _flatten_exchange_account(
    api_key: str,
    api_secret: str,
    testnet: bool,
    *,
    flatten_all: bool,
    symbols: list[str],
) -> None:
    if not api_key or not api_secret:
        raise RuntimeError("Flatten requires BINANCE_API_KEY and BINANCE_API_SECRET.")

    async with BinanceClient(api_key=api_key, api_secret=api_secret, testnet=testnet) as client:
        target_symbols = list(symbols)
        if flatten_all:
            all_positions = await client.get_positions()
            target_symbols = sorted({
                str(p.get("symbol", "") or "")
                for p in all_positions
                if abs(float(p.get("positionAmt", 0) or 0)) > 1e-12
            })

        if not target_symbols:
            logger.warning("[Flatten] No open positions detected; skipping.")
            return

        logger.warning("[Flatten] Cancelling orders for %d symbols...", len(target_symbols))
        for sym in target_symbols:
            try:
                await client.cancel_all_orders(sym)
            except Exception as e:
                logger.warning("[Flatten] cancel_all_orders failed for %s: %s", sym, e)

        logger.warning("[Flatten] Closing positions via reduce-only market orders...")
        try:
            await client.close_all_positions(symbols=None if flatten_all else target_symbols)
        except Exception as e:
            logger.error("[Flatten] close_all_positions failed: %s", e)

        remaining = []
        try:
            after = await client.get_positions()
            for p in after:
                sym = str(p.get("symbol", "") or "")
                if not flatten_all and sym not in set(target_symbols):
                    continue
                amt = float(p.get("positionAmt", 0) or 0)
                if abs(amt) > 1e-12:
                    remaining.append((sym, str(p.get("positionSide", "BOTH") or "BOTH"), amt))
        except Exception as e:
            logger.warning("[Flatten] verification get_positions failed: %s", e)

        if remaining:
            logger.error("[Flatten] Remaining open positions detected: %s", remaining[:20])
        else:
            logger.warning("[Flatten] Account is flat for requested scope.")


def main() -> None:
    # Load environment variables.
    # Prefer the nearest .env from the current working directory (common in Windows IDE runs),
    # then fall back to the repository-local .env beside this script.
    env_found = find_dotenv(usecwd=True)
    loaded_env_path: str | None = None
    if env_found:
        load_dotenv(env_found)
        loaded_env_path = env_found
    else:
        script_dir = Path(__file__).resolve().parent
        env_candidates = [
            script_dir / ".env",
            script_dir.parent / ".env",
            script_dir.parent / "6celue" / ".env",
        ]
        for env_path in env_candidates:
            if env_path.exists():
                load_dotenv(env_path)
                loaded_env_path = str(env_path)
                break

    args = parse_args()
    setup_logging(level=args.log_level, console=True)
    logging.raiseExceptions = False

    import dashboard.state as dashboard_state
    logger.info("Env LIVE_TRADING: %s", os.environ.get("LIVE_TRADING", "<none>"))
    logger.info("Args live: %s", args.live)
    logger.info("Runtime main: %s", Path(__file__).resolve())
    logger.info("Runtime root: %s", ROOT)
    logger.info("dashboard.state: %s", Path(dashboard_state.__file__).resolve())
    logger.info("dashboard.STATE_DIR: %s", dashboard_state.STATE_DIR)

    if args.reset:
        # Use same STATE_DIR as dashboard/state.py
        from dashboard.state import STATE_DIR as DASHBOARD_STATE_DIR
        reset_paths = [
            DASHBOARD_STATE_DIR / "state.json",
            DASHBOARD_STATE_DIR / "event_state.json",
            ROOT / "data" / "streak_state.json",
            ROOT / "logs" / "trading_system.log",
            ROOT / "logs" / "main_v5_stdout.log",
            ROOT / "logs" / "main_v5_stderr.log",
            ROOT / "shared" / "vault" / "stargold" / "diagnostics.log",
        ]
        for p in reset_paths:
            try:
                if p.exists():
                    p.unlink()
            except Exception as e:
                logger.warning("Reset cleanup failed for %s: %s", p, e)

    logger.info("Dotenv loaded: %s", loaded_env_path or "<none>")
    logger.info(
        "Proxy env: HTTP_PROXY=%s HTTPS_PROXY=%s",
        "set" if os.environ.get("HTTP_PROXY") else "<none>",
        "set" if os.environ.get("HTTPS_PROXY") else "<none>",
    )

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

    if not os.environ.get("HTTPS_PROXY") and os.environ.get("HTTP_PROXY"):
        logger.warning("HTTPS_PROXY is not set (HTTP_PROXY is set). HTTPS requests may not use the proxy.")

    logger.info("API key loaded: %s", "yes" if args.api_key else "no")
    logger.info("API secret loaded: %s", "yes" if args.api_secret else "no")

    leverage_cap = 60
    if int(args.leverage or 0) <= 0:
        args.leverage = leverage_cap
    elif int(args.leverage) > leverage_cap:
        logger.warning("Capping leverage from %dx to %dx", int(args.leverage), leverage_cap)
        args.leverage = leverage_cap

    notional_cap = 1200.0
    if float(args.max_notional_usd or 0.0) <= 0:
        args.max_notional_usd = notional_cap
    elif float(args.max_notional_usd) > notional_cap:
        logger.warning(
            "Capping max_notional_usd from $%.2f to $%.2f",
            float(args.max_notional_usd),
            notional_cap,
        )
        args.max_notional_usd = notional_cap

    risk_cap = 20.0
    if float(args.risk_usd or 0.0) <= 0:
        args.risk_usd = risk_cap
    elif float(args.risk_usd) > risk_cap:
        logger.warning("Capping risk_usd from $%.2f to $%.2f", float(args.risk_usd), risk_cap)
        args.risk_usd = risk_cap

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
        if args.flatten_all:
            loop.run_until_complete(
                _flatten_exchange_account(
                    api_key=args.api_key,
                    api_secret=args.api_secret,
                    testnet=args.testnet,
                    flatten_all=True,
                    symbols=args.symbols,
                )
            )
            if args.flatten_only:
                return
        loop.run_until_complete(
            run_v5_trading_system(
                symbols=args.symbols,
                api_key=args.api_key,
                api_secret=args.api_secret,
                dry_run=dry_run,
                testnet=args.testnet,
                leverage=args.leverage,
                max_notional_usd=args.max_notional_usd,
                risk_usd=args.risk_usd,
                no_backfill=args.no_backfill,
            )
        )
    except KeyboardInterrupt:
        logger.info("Keyboard interrupt, exiting...")
    finally:
        loop.close()


if __name__ == "__main__":
    main()
