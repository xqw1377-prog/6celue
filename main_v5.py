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
import hashlib
import json
import logging
import math
import os
import signal
import sys
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime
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

DEFAULT_LEVERAGE = 50
HEARTBEAT_INTERVAL_S = 10
from dashboard.state import AccountBalance, AgentSnapshot, DashboardState, EventState, FundAllocation, SignalRecord, StateWriter, TradeRecord, read_event_state, verify_state_stability
from dashboard.state import ExchangePosition
from dashboard.state import STATE_DIR as DASHBOARD_STATE_DIR
from engine.alpha_override import BTCDirectionManager
from engine.global_risk_manager import CoinPosition, get_global_risk_manager, init_global_risk_manager
from engine.strategy_pack import StrategyPack, read_strategy_pack
from engine.trader import V4LiveTrader, Bar, EventType, Side, TradeEvent, OpenPosition
from exchange.binance_client import BinanceClient
from exchange.binance_ws import MultiStreamManager
from utils.logger import setup_logging

logger = logging.getLogger(__name__)

# Default curated 24-symbol pool

LIVE_ENABLE_GRM = False
LIVE_GRM_NOTIONAL_CAP_USD = 0.0
LIVE_GRM_LEVERAGE_CAP = 0
DEFAULT_SYMBOLS = [
    "ADAUSDT",
    "ADAUSDT",
    "AVAXUSDT",
    "DOGEUSDT",
    "ETHUSDT",
    "FETUSDT",
    "HYPEUSDT",
    "LTCUSDT",
    "RENDERUSDT",
    "SOLUSDT",
    "SUIUSDT",
    "XMRUSDT",
    "XRPUSDT",
]

ROOT = Path(__file__).resolve().parent
EVENT_ACTIONABLE_MODES = {"PANIC_EXIT", "FORCE_LONG", "FORCE_SHORT"}
EVENT_ENTRY_NOTIONAL_USD = 5.0
EVENT_ENTRY_MAX_SYMBOLS = 2
STRATEGY_PARITY_MODE = str(os.environ.get("V5_STRATEGY_PARITY_MODE", "0") or "0").strip().lower() in {"1", "true", "yes", "y", "on"}
DISABLE_NEW_OPENS = str(os.environ.get("DISABLE_NEW_OPENS", "0") or "0").strip().lower() in {"1", "true", "yes", "y", "on"}
DISABLE_TRADECHAIN_RISK = str(os.environ.get("V5_DISABLE_TRADECHAIN_RISK", os.environ.get("V5_EXECUTE_STRATEGY_ONLY", "0")) or "0").strip().lower() in {"1", "true", "yes", "y", "on"}
PURE_EXECUTOR_MODE = str(os.environ.get("V5_PURE_EXECUTOR", "0") or "0").strip().lower() in {"1", "true", "yes", "y", "on"}
_DISABLE_NEW_OPENS_SYMBOLS_RAW = str(os.environ.get("DISABLE_NEW_OPENS_SYMBOLS", "") or "").strip().upper()
if _DISABLE_NEW_OPENS_SYMBOLS_RAW:
    _disable_new_opens_symbols = {s.strip() for s in _DISABLE_NEW_OPENS_SYMBOLS_RAW.split(",") if s.strip()}
else:
    _disable_new_opens_symbols = set()

_OPEN_ALLOW_CACHE_PATH: Path | None = None
_OPEN_ALLOW_CACHE_MTIME: float = 0.0
_OPEN_ALLOW_CACHE_SYMBOLS: set[str] | None = None


def _load_open_allow_symbols(state_dir: Path) -> set[str] | None:
    global _OPEN_ALLOW_CACHE_PATH, _OPEN_ALLOW_CACHE_MTIME, _OPEN_ALLOW_CACHE_SYMBOLS
    path = state_dir / "open_allow_symbols.json"
    try:
        if not path.exists():
            if _OPEN_ALLOW_CACHE_PATH == path:
                _OPEN_ALLOW_CACHE_MTIME = 0.0
                _OPEN_ALLOW_CACHE_SYMBOLS = None
            return None
        mtime = float(path.stat().st_mtime)
        if _OPEN_ALLOW_CACHE_PATH == path and mtime == _OPEN_ALLOW_CACHE_MTIME:
            return _OPEN_ALLOW_CACHE_SYMBOLS
        obj = json.loads(path.read_text(encoding="utf-8"))
        items: list[Any]
        if isinstance(obj, dict):
            items = obj.get("symbols") or obj.get("allow") or []
        elif isinstance(obj, list):
            items = obj
        else:
            items = []
        syms: set[str] = set()
        for it in items:
            s = str(it or "").strip().upper()
            if not s:
                continue
            if not s.endswith("USDT") and s.isalpha():
                s = s + "USDT"
            syms.add(s)
        _OPEN_ALLOW_CACHE_PATH = path
        _OPEN_ALLOW_CACHE_MTIME = mtime
        _OPEN_ALLOW_CACHE_SYMBOLS = syms
        return syms
    except Exception as e:
        logger.error("Failed to load open_allow_symbols.json: %s", e)
        return None

# Symbol whitelist/blacklist control (per docs/TRADING_CHAIN_SYNC_v1.md)
_ACTIVE_SYMBOLS = str(os.environ.get("V5_ACTIVE_SYMBOLS", "") or "").strip().upper()
_DISABLED_SYMBOLS = str(os.environ.get("V5_DISABLED_SYMBOLS", "") or "").strip().upper()

if _ACTIVE_SYMBOLS:
    # Whitelist mode: only listed symbols are active
    _allowed = {s.strip() for s in _ACTIVE_SYMBOLS.split(",") if s.strip()}
    DEFAULT_SYMBOLS = [s for s in DEFAULT_SYMBOLS if s.upper() in _allowed or s.upper().replace("USDT", "") in _allowed]
elif _DISABLED_SYMBOLS:
    # Blacklist mode: listed symbols are excluded
    _blocked = {s.strip() for s in _DISABLED_SYMBOLS.split(",") if s.strip()}
    DEFAULT_SYMBOLS = [s for s in DEFAULT_SYMBOLS if s.upper() not in _blocked and s.upper().replace("USDT", "") not in _blocked]


def _reset_history_keep_positions() -> None:
    from dashboard.state import STATE_DIR as DASHBOARD_STATE_DIR

    state_path = DASHBOARD_STATE_DIR / "state.json"
    if not state_path.exists():
        logger.info("[ResetHistory] state.json not found, skipping history reset: %s", state_path)
        return

    with open(state_path, "r", encoding="utf-8") as f:
        data = json.load(f)

    now_ts = time.time()
    data["trades"] = []
    data["signals"] = []
    data["reviews"] = []
    data["pending_suggestions"] = []
    data["system_start_time"] = now_ts
    data["last_update"] = now_ts

    for snap in (data.get("agents", {}) or {}).values():
        if not isinstance(snap, dict):
            continue
        snap["total_trades"] = 0
        snap["winning_trades"] = 0

    tmp_path = state_path.with_suffix(".json.tmp")
    with open(tmp_path, "w", encoding="utf-8") as f:
        json.dump(data, f)
        f.flush()
        os.fsync(f.fileno())
    os.replace(tmp_path, state_path)
    logger.info("[ResetHistory] Cleared historical trades/signals/reviews and reset counters, preserving positions: %s", state_path)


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


def _merge_live_position_into_state(
    v5_state: dict,
    *,
    exchange_position_open: bool | None,
    exchange_entry_price: float | None,
    exchange_position_qty: float | None,
    exchange_position_side: str | None,
    exchange_update_time: float,
    position_sl: float,
) -> dict:
    if not isinstance(v5_state, dict):
        return v5_state
    merged = dict(v5_state)
    pos = dict(merged.get("position") or {})
    if exchange_position_open:
        if exchange_entry_price and exchange_entry_price > 0:
            pos["entry_price"] = float(exchange_entry_price)
        if exchange_position_qty and exchange_position_qty > 0:
            pos["entry_qty"] = float(exchange_position_qty)
        if position_sl and position_sl > 0:
            pos["stop_loss"] = float(position_sl)
        if exchange_position_side:
            pos["side"] = "LONG" if str(exchange_position_side).upper() == "BUY" else "SHORT"
        if (not pos.get("entry_time")) and exchange_update_time > 0:
            pos["entry_time"] = exchange_update_time / 1000.0
        merged["position"] = pos if pos else None
    else:
        merged["position"] = None
    return merged


def _evt_side_value(evt: TradeEvent) -> str:
    side_obj = getattr(evt, "side", None)
    return str(getattr(side_obj, "value", side_obj) or "").upper()


def _compose_parity_invalid_reason(prefix: str, missing: list[str]) -> str:
    prefix_norm = str(prefix or "").strip()
    if missing:
        suffix = "missing:" + ",".join(missing)
        return f"{prefix_norm}|{suffix}" if prefix_norm else suffix
    return prefix_norm


async def _backfill_trade_history_from_exchange(
    state_writer: StateWriter,
    client: BinanceClient,
    symbols: list[str],
    start_ts: float,
) -> int:
    """Backfill missing completed trades from recent Binance user trade history.

    Fills from the same orderId are aggregated into a single TradeRecord so that
    one position close = one trade record with the correct total PnL.
    """

    def _finalize_trade_parity_fields(trade: Any) -> None:
        """Normalize parity fields so exchange/local records share one schema."""
        open_coid = str(getattr(trade, "open_client_order_id", "") or "").strip()
        close_coid = str(getattr(trade, "close_client_order_id", "") or "").strip()
        open_from_close = False
        if not open_coid:
            # fallback to close coid when we only have a close order mapping
            open_coid = str(close_coid or "").strip()
            if open_coid:
                trade.open_client_order_id = open_coid
                open_from_close = True
        if not close_coid and str(getattr(trade, "client_order_id", "") or "").strip():
            close_coid = str(getattr(trade, "client_order_id", "") or "").strip()
            trade.close_client_order_id = close_coid
        if not str(getattr(trade, "client_order_id", "") or "").strip() and close_coid:
            trade.client_order_id = close_coid

        if not str(getattr(trade, "position_lifecycle_id", "") or "").strip() and open_coid:
            trade.position_lifecycle_id = open_coid
        if not str(getattr(trade, "signal_id", "") or "").strip():
            seed = open_coid or close_coid or f"{getattr(trade, 'symbol', '')}_{int(float(getattr(trade, 'closed_at', 0.0) or 0.0))}"
            trade.signal_id = str(seed)

        # If fill fields are absent, use available trade-level values as conservative fallback.
        if float(getattr(trade, "open_fill_ts", 0.0) or 0.0) <= 0:
            trade.open_fill_ts = float(getattr(trade, "opened_at", 0.0) or 0.0)
        if float(getattr(trade, "open_fill_price", 0.0) or 0.0) <= 0:
            trade.open_fill_price = float(getattr(trade, "entry_price", 0.0) or 0.0)
        if float(getattr(trade, "open_fill_qty", 0.0) or 0.0) <= 0:
            trade.open_fill_qty = abs(float(getattr(trade, "quantity", 0.0) or 0.0))
        if float(getattr(trade, "close_fill_ts", 0.0) or 0.0) <= 0:
            trade.close_fill_ts = float(getattr(trade, "closed_at", 0.0) or 0.0)
        if float(getattr(trade, "close_fill_price", 0.0) or 0.0) <= 0:
            trade.close_fill_price = float(getattr(trade, "exit_price", 0.0) or 0.0)
        if float(getattr(trade, "close_fill_qty", 0.0) or 0.0) <= 0:
            trade.close_fill_qty = abs(float(getattr(trade, "quantity", 0.0) or 0.0))

        missing: list[str] = []
        if not str(getattr(trade, "signal_id", "") or "").strip():
            missing.append("signal_id")
        if not str(getattr(trade, "position_lifecycle_id", "") or "").strip():
            missing.append("position_lifecycle_id")
        if not str(getattr(trade, "open_client_order_id", "") or "").strip():
            missing.append("open_client_order_id")
        if not str(getattr(trade, "close_client_order_id", "") or "").strip():
            missing.append("close_client_order_id")
        if open_from_close and str(open_coid or "").strip():
            missing.append("open_coid_fallback")
        if float(getattr(trade, "open_fill_ts", 0.0) or 0.0) <= 0 or float(getattr(trade, "open_fill_price", 0.0) or 0.0) <= 0 or float(getattr(trade, "open_fill_qty", 0.0) or 0.0) <= 0:
            missing.append("open_fill")
        if float(getattr(trade, "close_fill_ts", 0.0) or 0.0) <= 0 or float(getattr(trade, "close_fill_price", 0.0) or 0.0) <= 0 or float(getattr(trade, "close_fill_qty", 0.0) or 0.0) <= 0:
            missing.append("close_fill")
        trade.invalid_for_parity = bool(missing)
        existing_reason = str(getattr(trade, "invalid_reason", "") or "").strip()
        reason_prefix = existing_reason or str(getattr(trade, "signal_type", "") or "").strip().lower()
        trade.invalid_reason = _compose_parity_invalid_reason(reason_prefix, missing)

    existing_ids = {t.signal_id for t in state_writer._state.trades}
    existing_order_keys = {(str(t.symbol or "").upper(), int(t.order_id or 0)) for t in state_writer._state.trades if int(t.order_id or 0) > 0}
    added = 0
    executed_by_symbol: dict[str, list[SignalRecord]] = {}
    try:
        for s in state_writer._state.signals:
            if str(getattr(s, "signal_type", "") or "").upper() != "V5":
                continue
            if str(getattr(s, "action", "") or "").lower() != "executed":
                continue
            sym = str(getattr(s, "symbol", "") or "").upper()
            if not sym:
                continue
            executed_by_symbol.setdefault(sym, []).append(s)
        for sym in executed_by_symbol:
            executed_by_symbol[sym].sort(key=lambda x: float(getattr(x, "timestamp", 0.0) or 0.0))
    except Exception:
        executed_by_symbol = {}

    for symbol in symbols:
        try:
            user_trades = await client.get_user_trades(symbol, limit=100)
            logger.info("[%s] Trade backfill: fetched %d trades", symbol, len(user_trades))
        except Exception as e:
            logger.warning("[%s] Trade history backfill failed: %s", symbol, e)
            continue

        order_id_to_coid: dict[int, str] = {}
        try:
            recent_orders = await client.get_all_orders(symbol, limit=200)
            for o in recent_orders:
                oid = int(o.get("orderId", 0) or 0)
                coid = str(o.get("clientOrderId", "") or "")
                if oid > 0 and coid:
                    order_id_to_coid[oid] = coid
        except Exception as e:
            logger.debug("[%s] Trade backfill: failed to load recent orders for clientOrderId mapping: %s", symbol, e)

        # Group fills by orderId so one close order = one aggregated trade
        from collections import defaultdict
        order_fills: dict[int, list[dict]] = defaultdict(list)
        for trade in user_trades:
            realized_pnl = float(trade.get("realizedPnl", 0) or 0)
            if abs(realized_pnl) <= 1e-12:
                continue
            oid = int(trade.get("orderId", 0) or 0)
            order_fills[oid].append(trade)

        for order_id, fills in order_fills.items():
            if (str(symbol).upper(), int(order_id or 0)) in existing_order_keys:
                continue
            # Aggregate: sum PnL and qty, use latest fill time, volume-weighted avg exit price
            total_pnl = sum(float(f.get("realizedPnl", 0) or 0) for f in fills)
            total_qty = sum(float(f.get("qty", 0) or 0) for f in fills)
            latest_fill = max(fills, key=lambda f: int(f.get("time", 0) or 0))
            latest_time_ms = int(latest_fill.get("time", 0) or 0)
            closed_at = latest_time_ms / 1000 if latest_time_ms > 0 else time.time()
            if closed_at < float(start_ts or 0.0):
                continue

            # Volume-weighted average exit price
            px_sum = sum(float(f.get("price", 0) or 0) * float(f.get("qty", 0) or 0) for f in fills)
            exit_price = (px_sum / total_qty) if total_qty > 0 else float(latest_fill.get("price", 0) or 0)

            mapped_coid = order_id_to_coid.get(order_id, "")
            signal_id = mapped_coid or f"hist_{symbol}_{order_id}_{latest_time_ms}"
            if signal_id in existing_ids:
                continue
            # Also skip if per-fill IDs were already recorded (backward compat)
            fill_ids = {f"hist_{symbol}_{order_id}_{int(f.get('time', 0) or 0)}" for f in fills}
            if fill_ids & existing_ids:
                continue

            buyer = bool(latest_fill.get("buyer", False))
            close_side = str(latest_fill.get("side", "") or ("BUY" if buyer else "SELL"))
            outcome = "tp" if total_pnl > 0 else "sl"
            position_side = "BUY" if close_side == "SELL" else "SELL"

            if total_qty > 0 and exit_price > 0:
                if close_side == "SELL":
                    entry_price = exit_price - total_pnl / total_qty
                else:
                    entry_price = exit_price + total_pnl / total_qty
            else:
                entry_price = exit_price

            logger.info("[%s] Trade backfill: id=%s %s entry=%.4f exit=%.4f pnl=%.4f %s (fills=%d)",
                        symbol, signal_id, position_side, entry_price, exit_price, total_pnl, outcome, len(fills))

            hist_trade = TradeRecord(
                signal_id=signal_id,
                position_lifecycle_id="",
                order_id=int(order_id or 0),
                client_order_id=str(mapped_coid or ""),
                open_client_order_id="",
                close_client_order_id=str(mapped_coid or ""),
                symbol=symbol,
                side=position_side,
                entry_price=entry_price,
                exit_price=exit_price,
                quantity=total_qty,
                pnl_usd=total_pnl,
                pnl_r=0.0,
                outcome=outcome,
                opened_at=max(closed_at - 60.0, 0.0),
                closed_at=closed_at,
                omega_at_entry=0.0,
                signal_type="V5_HIST_SYNC",
                exit_reason_cn="历史补账",
                close_fill_ts=closed_at,
                close_fill_price=exit_price,
                close_fill_qty=abs(float(total_qty or 0.0)),
            )
            try:
                sym_exec = executed_by_symbol.get(str(symbol).upper()) or []
                if sym_exec:
                    best = None
                    best_ts = 0.0
                    for s in reversed(sym_exec):
                        ts = float(getattr(s, "timestamp", 0.0) or 0.0)
                        if ts <= float(closed_at) + 1.0:
                            best = s
                            best_ts = ts
                            break
                    if best is not None:
                        coid = str(getattr(best, "client_order_id", "") or "").strip()
                        if coid:
                            hist_trade.open_client_order_id = coid
                        if best_ts > 0:
                            hist_trade.opened_at = best_ts
            except Exception:
                pass
            _finalize_trade_parity_fields(hist_trade)
            state_writer.record_trade(hist_trade)
            existing_ids.add(signal_id)
            existing_order_keys.add((str(symbol).upper(), int(order_id or 0)))
            added += 1

    return added


@dataclass
class V5AgentState:
    """State for a single V5 trading agent."""
    symbol: str
    trader: V4LiveTrader
    position_open: bool = False
    entry_price: float = 0.0
    entry_omega: float = 0.0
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
        max_notional_usd: float = 0.0,
        risk_usd: float = 20.0,
        state_writer: Optional[StateWriter] = None,
        orphan_only: bool = False,
    ) -> None:
        self.symbol = symbol
        self.trader = trader
        self.client = binance_client
        self.dry_run = dry_run
        self.leverage = leverage
        self.max_notional_usd = max_notional_usd
        self.risk_usd = risk_usd
        self.state_writer = state_writer
        self.orphan_only = bool(orphan_only)
        self.state = V5AgentState(
            symbol=symbol,
            trader=trader,
        )
        self._logger = logging.getLogger(f"v5agent.{symbol}")
        self._historical_loaded = False
        self.event_mode = "NORMAL"
        self._ws_last_msg_ts: float = 0.0
        self._last_closed_kline_start_ms: int = 0
        self._last_fallback_poll_ts: float = 0.0
        self._exchange_desync_miss_count: int = 0
        self._last_open_fill_ts: float = 0.0
        self._last_open_fill_price: float = 0.0
        self._last_open_fill_qty: float = 0.0
        self._last_filter_reject_ts: float = 0.0
        self._last_filter_reject_reason: str = ""
        self._last_open_order_id: int = 0
        self._last_open_client_order_id: str = ""
        self._last_close_order_id: int = 0
        self._last_close_client_order_id: str = ""
        self._kline_interval_ms: int = 180_000
        self._ws_dup_count: int = 0
        self._ws_late_count: int = 0
        self._ws_gap_count: int = 0
        self._ws_gap_bars_total: int = 0
        self._ws_last_closed_close_time_ms: int = 0
        self._ws_last_gap_bars: int = 0
        self._ws_last_gap_from_ms: int = 0
        self._ws_last_gap_to_ms: int = 0
        self._ws_last_anomaly_ts: float = 0.0
        self._ws_recent_closed: deque[dict[str, Any]] = deque(maxlen=200)
        self._cfg_path: str = str(getattr(trader, "_config_path", "") or "")
        self._cfg_sha1: str = str(getattr(trader, "_config_sha1", "") or "")
        self._live_feed_record_path: Optional[Path] = None
        rec_dir = str(os.environ.get("V5_LIVE_FEED_RECORD_DIR", "") or "").strip()
        if rec_dir:
            rp = Path(rec_dir)
            if not rp.is_absolute():
                rp = _ROOT / rp
            p = rp / "bars" / f"{self.symbol}.jsonl"
            try:
                p.parent.mkdir(parents=True, exist_ok=True)
                self._live_feed_record_path = p
            except Exception:
                self._live_feed_record_path = None

    def _map_open_reject_to_execution_event(self, reason: str) -> tuple[str, str]:
        head = (reason or "").split("|")[0].strip()
        h = head
        order_prefixes = (
            "OrderFailed:",
            "SetLeverageFailed:",
            "StopLossPlacementFailed:",
            "StopLossPlacementException:",
            "InvalidEntryPrice:",
            "StopDistanceTooSmall:",
            "MinNotionalTooHigh:",
            "QuantityInvalid:",
            "ReverseCloseFailed:",
            "ReverseCloseNoPosition",
            "ExchangePositionCheckFailed:",
        )
        if any(h.startswith(p) for p in order_prefixes):
            return "order", "ORDER_FAILED"
        return "gate", "GATE_BLOCKED"

    def _record_execution_event(
        self,
        *,
        stage: str,
        event: str,
        reason: str = "",
        side: str = "",
        client_order_id: str = "",
        order_id: int = 0,
        position_lifecycle_id: str = "",
        fill_price: float = 0.0,
        fill_qty: float = 0.0,
        bar_ts_ms: int | None = None,
        payload: dict[str, Any] | None = None,
    ) -> None:
        if not self.state_writer:
            return
        try:
            _bt = int(bar_ts_ms) if bar_ts_ms is not None else int(getattr(self, "_last_closed_kline_start_ms", 0) or 0)
            rec: dict[str, Any] = {
                "ts": time.time(),
                "stage": str(stage or ""),
                "event": str(event or ""),
                "symbol": str(self.symbol or ""),
                "side": str(side or ""),
                "reason": str(reason or "")[:4000],
                "client_order_id": str(client_order_id or "")[:128],
                "order_id": int(order_id or 0),
                "position_lifecycle_id": str(position_lifecycle_id or "")[:128],
            }
            if _bt > 0:
                rec["bar_ts_ms"] = int(_bt)
            if float(fill_price or 0.0) != 0.0:
                rec["fill_price"] = float(fill_price)
            if float(fill_qty or 0.0) != 0.0:
                rec["fill_qty"] = float(fill_qty)
            if isinstance(payload, dict) and payload:
                rec["payload"] = payload
            self.state_writer.record_execution_event(rec)
        except Exception:
            pass

    def _record_open_signal(self, evt: TradeEvent, action: str, reason: str, *, order_id: int = 0, client_order_id: str = "") -> None:
        if not self.state_writer:
            return
        from dashboard.state import SignalRecord
        omega = getattr(evt, "omega", None)
        if omega is None:
            omega = getattr(self.trader, "_cur_omega", 0.0)
        signal = SignalRecord(
            timestamp=time.time(),
            symbol=self.symbol,
            signal_type="V5",
            side=str(getattr(evt.side, "value", evt.side) or ""),
            order_id=int(order_id or 0),
            client_order_id=str(client_order_id or ""),
            omega=float(omega or 0.0),
            entry_price=float(getattr(evt, "entry_price", 0.0) or 0.0),
            action=action,
            reject_reason=str(reason or ""),
            signal_tier=getattr(self.trader, "signal_tier", ""),
        )
        self.state_writer.record_signal(signal)
        self.state_writer.flush()
        if str(action or "").lower() == "rejected":
            stg, evn = self._map_open_reject_to_execution_event(str(reason or ""))
            self._record_execution_event(
                stage=stg,
                event=evn,
                reason=str(reason or ""),
                side=str(getattr(evt.side, "value", evt.side) or ""),
                client_order_id=str(client_order_id or ""),
                order_id=int(order_id or 0),
                position_lifecycle_id=str(client_order_id or "").strip(),
            )
            try:
                self.state_writer.flush()
            except Exception:
                pass

    def _make_client_order_id(self, kind: str) -> str:
        sym = str(self.symbol or "").upper()
        coin = sym[:-4] if sym.endswith("USDT") else sym
        coin = coin[:6]
        ms = int(getattr(self, "_last_closed_kline_start_ms", 0) or 0)
        if ms <= 0:
            ms = int(time.time() * 1000)
        seq = int(getattr(self, "_coid_seq", 0) or 0) + 1
        if seq >= 10000:
            seq = 1
        self._coid_seq = seq
        base = f"V5{str(kind or 'X').upper()[:1]}_{coin}_{ms}_{seq:04d}"
        return base[:36]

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
        order_id = 0
        client_order_id = ""
        open_client_order_id = str(local_position.get("open_client_order_id", "") or "").strip()
        if not open_client_order_id:
            open_client_order_id = str(getattr(self, "_last_open_client_order_id", "") or "").strip()
        if open_client_order_id:
            try:
                for s in reversed(self.state_writer._state.signals):
                    if str(getattr(s, "signal_type", "") or "").upper() != "V5":
                        continue
                    if str(getattr(s, "action", "") or "").lower() != "executed":
                        continue
                    if str(getattr(s, "symbol", "") or "").upper() != str(self.symbol or "").upper():
                        continue
                    if str(getattr(s, "client_order_id", "") or "").strip() == open_client_order_id:
                        opened_at = float(getattr(s, "timestamp", 0.0) or 0.0)
                        break
            except Exception:
                pass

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
            order_id_to_coid: dict[int, str] = {}
            recent_orders = await self.client.get_all_orders(self.symbol, limit=80)
            for o in recent_orders:
                oid = int(o.get("orderId", 0) or 0)
                coid = str(o.get("clientOrderId", o.get("clientAlgoId", "")) or "").strip()
                if oid > 0 and coid:
                    order_id_to_coid[oid] = coid

            from collections import defaultdict
            recent_trades = await self.client.get_user_trades(self.symbol, limit=80)
            order_fills: dict[int, list[dict[str, Any]]] = defaultdict(list)
            for tr in recent_trades:
                realized_pnl = float(tr.get("realizedPnl", 0) or 0.0)
                if abs(realized_pnl) <= 1e-12:
                    continue
                oid = int(tr.get("orderId", 0) or 0)
                if oid <= 0:
                    continue
                order_fills[oid].append(tr)

            best_oid = 0
            best_score: tuple[int, float, float, int] | None = None
            if order_fills:
                for oid, fills in order_fills.items():
                    latest_fill = max(fills, key=lambda f: int(f.get("time", 0) or 0))
                    dt_ms = int(latest_fill.get("time", 0) or 0)
                    close_side = str(latest_fill.get("side", "") or "").upper()
                    realized_sum = sum(float(f.get("realizedPnl", 0) or 0.0) for f in fills)
                    qty_sum = sum(abs(float(f.get("qty", 0) or 0.0)) for f in fills)
                    px_sum = sum(float(f.get("price", 0) or 0.0) * abs(float(f.get("qty", 0) or 0.0)) for f in fills)
                    vwap = (px_sum / qty_sum) if qty_sum > 0 else float(latest_fill.get("price", 0) or 0.0)
                    pseudo_trade = {
                        "side": close_side,
                        "realizedPnl": realized_sum,
                        "qty": qty_sum,
                        "price": vwap,
                    }
                    score3 = _trade_score(pseudo_trade)
                    score = (int(score3[0]), float(score3[1]), float(score3[2]), int(dt_ms))
                    if best_score is None or score > best_score:
                        best_score = score
                        best_oid = oid

            if best_oid > 0 and best_score is not None:
                fills = order_fills.get(best_oid) or []
                latest_fill = max(fills, key=lambda f: int(f.get("time", 0) or 0))
                trade_time_ms = int(latest_fill.get("time", 0) or 0)
                close_side = str(latest_fill.get("side", "") or "").upper()
                total_pnl = sum(float(f.get("realizedPnl", 0) or 0.0) for f in fills)
                total_qty = sum(abs(float(f.get("qty", 0) or 0.0)) for f in fills)
                px_sum = sum(float(f.get("price", 0) or 0.0) * abs(float(f.get("qty", 0) or 0.0)) for f in fills)
                vwap = (px_sum / total_qty) if total_qty > 0 else float(latest_fill.get("price", 0) or 0.0)
                if close_side in {"BUY", "SELL"}:
                    side = close_side
                if vwap > 0:
                    exit_price = vwap
                if total_qty > 0:
                    quantity = total_qty
                pnl_usd = total_pnl
                if trade_time_ms > 0:
                    closed_at = trade_time_ms / 1000.0
                    signal_suffix = trade_time_ms
                order_id = int(best_oid or 0)
                client_order_id = str(order_id_to_coid.get(order_id, "") or "").strip()
                if order_id > 0:
                    signal_suffix = order_id if trade_time_ms <= 0 else int(f"{order_id}{trade_time_ms}")
                signal_type = "V5_SYNC_TRADE_MATCH"

            filled_orders = [o for o in recent_orders if str(o.get("status", "")).upper() == "FILLED"]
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
                if order_id > 0:
                    client_order_id = str(order_id_to_coid.get(order_id, "") or "").strip()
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

        # Calculate pnl_r for sync trades
        stop_loss = float(local_position.get("stop_loss", 0.0) or 0.0)
        risk_usd = abs(entry_price - stop_loss) * quantity if entry_price > 0 and stop_loss > 0 and quantity > 0 else 0.0

        if outcome == "tp" and pnl_usd < 0:
            pnl_usd = abs(pnl_usd)
        elif outcome == "sl" and pnl_usd > 0:
            pnl_usd = -abs(pnl_usd)

        missing: list[str] = []
        if not str(open_client_order_id or "").strip():
            missing.append("open_client_order_id")
        if not str(client_order_id or "").strip():
            missing.append("close_client_order_id")
        if float(opened_at or 0.0) <= 0 or float(entry_price or 0.0) <= 0 or float(quantity or 0.0) <= 0:
            missing.append("open_fill")
        if float(closed_at or 0.0) <= 0 or float(exit_price or 0.0) <= 0 or float(quantity or 0.0) <= 0:
            missing.append("close_fill")
        trade = TradeRecord(
            signal_id=str(client_order_id or "").strip() or f"sync_{self.symbol}_{signal_suffix}",
            position_lifecycle_id=str(open_client_order_id or "").strip() or str(client_order_id or "").strip(),
            order_id=int(order_id or 0),
            client_order_id=str(client_order_id or "").strip(),
            open_client_order_id=str(open_client_order_id or ""),
            close_client_order_id=str(client_order_id or "").strip(),
            open_fill_ts=opened_at,
            open_fill_price=entry_price,
            open_fill_qty=quantity,
            close_fill_ts=closed_at,
            close_fill_price=exit_price,
            close_fill_qty=quantity,
            symbol=self.symbol,
            side=side,
            entry_price=entry_price,
            exit_price=exit_price,
            quantity=quantity,
            pnl_usd=pnl_usd,
            pnl_r=pnl_usd / risk_usd if risk_usd > 0 else 0.0,
            outcome=outcome,
            opened_at=opened_at,
            closed_at=closed_at,
            omega_at_entry=float(self.state.entry_omega or 0.0),
            signal_type=signal_type,
            exit_reason_cn="断线同步",
            invalid_for_parity=bool(missing),
            invalid_reason=_compose_parity_invalid_reason(f"sync_trade:{signal_type}", missing),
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
                if self._is_stop_like_order(o) or str(o.get("type", "")).upper() == "TAKE_PROFIT_MARKET"
            ]
            protective_orders.extend(
                o for o in open_algo_orders
                if self._is_stop_like_order(o) or str(o.get("type", o.get("orderType", o.get("algoType", ""))) or "").upper() == "TAKE_PROFIT_MARKET"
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
                self.trader.confirm_flatten_complete()
                self.state.position_open = False
                self.state.entry_price = 0.0
                self.state.unrealized_pnl = 0.0
                return

            if local_open and exchange_pos:
                amt = float(exchange_pos.get("positionAmt", 0) or 0)
                exchange_qty = abs(amt)
                exchange_leverage = int(float(exchange_pos.get("leverage", self.leverage) or self.leverage)) if exchange_pos else int(self.leverage)
                self.leverage = exchange_leverage
                self.trader.set_actual_leverage(exchange_leverage)
                try:
                    pos_obj = getattr(self.trader, "_position", None)
                    if pos_obj is not None and (not bool(getattr(pos_obj, "confirmed", True))):
                        fill_ts = float(time.time())
                        if float(exchange_pos.get("updateTime", 0) or 0) > 0:
                            fill_ts = float(exchange_pos.get("updateTime", 0) or 0) / 1000.0
                        self.trader.confirm_open_filled(entry_time=fill_ts, quantity=float(exchange_qty or 0.0))
                        self._last_open_fill_ts = time.time()
                        self._logger.warning(
                            "[%s] Reconnect sync: confirmed missing local position using exchange qty=%.8f updateTime=%.0f",
                            self.symbol,
                            float(exchange_qty or 0.0),
                            float(exchange_pos.get("updateTime", 0) or 0),
                        )
                except Exception as e:
                    self._logger.warning("[%s] Reconnect sync: confirm_open_filled failed: %s", self.symbol, e)
                position_side = str(exchange_pos.get("positionSide", "BOTH") or "BOTH").upper()
                restore_cooldown_s = float(os.environ.get("PROTECTIVE_RESTORE_COOLDOWN_S", "180") or 180)
                last_restore_ts = float(getattr(self, "_last_protective_restore_ts", 0.0) or 0.0)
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

                stop_loss = float(local_position.get("stop_loss", 0.0) or 0.0)
                sl_side = "SELL" if position_side == "LONG" else "BUY"
                has_stop = self._has_matching_stop_order(
                    protective_orders,
                    side=sl_side,
                    position_side=position_side,
                    stop_price=stop_loss,
                    quantity=exchange_qty,
                )
                if not has_stop and (time.time() - last_restore_ts) >= restore_cooldown_s:
                    if stop_loss > 0 and exchange_qty > 0:
                        await self._ensure_protective_stop(
                            position_side=position_side,
                            exchange_qty=exchange_qty,
                            stop_loss=stop_loss,
                            protective_orders=protective_orders,
                            restore_cooldown_s=restore_cooldown_s,
                        )
                elif not has_stop:
                    self._logger.warning(
                        "[%s] Reconnect sync: skip stop restore by cooldown remaining=%.1fs",
                        self.symbol,
                        max(0.0, restore_cooldown_s - (time.time() - last_restore_ts)),
                    )

                self.state.position_open = exchange_qty > 0
                self.state.entry_price = float(exchange_pos.get("entryPrice", self.state.entry_price) or self.state.entry_price)
                self.state.unrealized_pnl = float(exchange_pos.get("unRealizedProfit", 0) or 0.0)
                return

            if (not local_open) and exchange_pos:
                amt = float(exchange_pos.get("positionAmt", 0) or 0)
                self._logger.warning(
                    "[%s] Reconnect sync: exchange has position %.8f while local is flat; adopting orphan position for managed exits.",
                    self.symbol,
                    amt,
                )
                await self._adopt_exchange_orphan_position(exchange_pos, protective_orders)
                return

            self.state.position_open = False
            self.state.entry_price = 0.0
            self.state.unrealized_pnl = 0.0
        except Exception as e:
            self._logger.error("[%s] sync_position_from_exchange failed: %s", self.symbol, e)

    async def _adopt_exchange_orphan_position(
        self,
        exchange_pos: dict[str, Any],
        protective_orders: list[dict[str, Any]] | None = None,
    ) -> None:
        """Adopt an exchange-only position into local trader state.

        This prevents "orphan" live positions from losing strategy-managed exits.
        """
        try:
            amt = float(exchange_pos.get("positionAmt", 0) or 0.0)
            qty = abs(amt)
            if qty <= 1e-12:
                return
            side = Side.LONG if amt > 0 else Side.SHORT
            entry_price = float(exchange_pos.get("entryPrice", 0) or 0.0)
            if entry_price <= 0:
                entry_price = float(self.state.last_price or 0.0)
            if entry_price <= 0:
                self._logger.warning("[%s] orphan adoption skipped: invalid entry price", self.symbol)
                return

            entry_time = float(exchange_pos.get("updateTime", 0) or 0.0) / 1000.0
            if entry_time <= 0:
                entry_time = time.time()

            stop_loss = 0.0
            for o in (protective_orders or []):
                if not self._is_stop_like_order(o):
                    continue
                sp = float(o.get("stopPrice", o.get("triggerPrice", 0.0)) or 0.0)
                if sp <= 0:
                    continue
                if side == Side.LONG:
                    if sp < entry_price and (stop_loss <= 0 or sp > stop_loss):
                        stop_loss = sp
                else:
                    if sp > entry_price and (stop_loss <= 0 or sp < stop_loss):
                        stop_loss = sp

            atr = float(getattr(self.trader, "_cur_atr", float("nan")) or float("nan"))
            atr_distance = float(getattr(self.trader, "atr_sl", 1.0) or 1.0) * (atr if math.isfinite(atr) and atr > 0 else 0.0)
            if stop_loss > 0:
                risk_distance = max(abs(entry_price - stop_loss), 1e-8)
            else:
                risk_distance = max(atr_distance, entry_price * 0.002, 1e-8)
                stop_loss = (entry_price - risk_distance) if side == Side.LONG else (entry_price + risk_distance)

            self.trader._position = OpenPosition(
                side=side,
                entry_bar=int(getattr(self.trader, "_bar_idx", 0) or 0),
                entry_price=float(entry_price),
                entry_price_raw=float(entry_price),
                stop_loss=float(stop_loss),
                risk_distance=float(risk_distance),
                best_r=0.0,
                best_gain_pct=0.0,
                position_qty=float(qty),
                cost_per_side=float(getattr(self.trader, "cost_per_side", 0.0) or 0.0),
                entry_time=float(entry_time),
                confirmed=True,
            )
            try:
                ex_lev = int(float(exchange_pos.get("leverage", 0) or 0.0))
            except Exception:
                ex_lev = 0
            if ex_lev > 0:
                self.leverage = ex_lev
                try:
                    self.trader.set_actual_leverage(ex_lev)
                except Exception:
                    pass
            self.trader._pending_signal_bar = -1
            self.trader._pending_signal_side = None

            self.state.position_open = True
            self.state.entry_price = float(entry_price)
            self.state.unrealized_pnl = float(exchange_pos.get("unRealizedProfit", 0) or 0.0)
            self._last_open_fill_ts = float(entry_time)
            self._last_open_fill_price = float(entry_price)
            self._last_open_fill_qty = float(qty)

            stop_restored = await self._ensure_protective_stop(
                position_side=("LONG" if side == Side.LONG else "SHORT"),
                exchange_qty=float(qty),
                stop_loss=float(stop_loss),
                protective_orders=protective_orders or [],
                restore_cooldown_s=0.0,
                force=True,
            )
            if not stop_restored:
                self._logger.error("[%s] Orphan adoption left position without protective stop. Emergency closing.", self.symbol)
                try:
                    await self.client.close_position(self.symbol, client_order_id=self._make_client_order_id("C"))
                except Exception as close_exc:
                    self._logger.error("[%s] Emergency close failed after orphan stop restore failure: %s", self.symbol, close_exc)
                self.trader.force_flatten()
                self.trader.confirm_flatten_complete()
                self.state.position_open = False
                self.state.entry_price = 0.0
                self.state.unrealized_pnl = 0.0
                return

            coid = str(getattr(self, "_last_open_client_order_id", "") or "").strip()
            if not coid:
                coid = self._make_client_order_id("O")
                self._last_open_client_order_id = coid

            if self.state_writer and getattr(self.state_writer, "_state", None) is not None:
                try:
                    from dashboard.state import SignalRecord

                    exists = any(
                        str(getattr(s, "symbol", "") or "").upper() == str(self.symbol or "").upper()
                        and str(getattr(s, "client_order_id", "") or "").strip() == coid
                        for s in (self.state_writer._state.signals or [])
                    )
                    if not exists:
                        self.state_writer.record_signal(
                            SignalRecord(
                                timestamp=float(entry_time),
                                symbol=self.symbol,
                                signal_type="V5_SYNC_ADOPT",
                                side=("LONG" if side == Side.LONG else "SHORT"),
                                client_order_id=coid,
                                omega=float(getattr(self.trader, "_cur_omega", 0.0) or 0.0),
                                entry_price=float(entry_price),
                                action="executed",
                                reject_reason="ORPHAN_EXCHANGE_POSITION_ADOPTED",
                                signal_tier=getattr(self.trader, "signal_tier", ""),
                            )
                        )
                        self.state_writer.flush()
                except Exception as e:
                    self._logger.warning("[%s] orphan adoption signal record failed: %s", self.symbol, e)

            self._logger.warning(
                "[%s] orphan position adopted: side=%s qty=%.8f entry=%.8f sl=%.8f",
                self.symbol,
                "LONG" if side == Side.LONG else "SHORT",
                qty,
                entry_price,
                stop_loss,
            )
        except Exception as e:
            self._logger.error("[%s] orphan adoption failed: %s", self.symbol, e)

    async def _sync_dashboard_state_after_trade(self, reason: str) -> None:
        if self.dry_run or not self.client or not self.state_writer:
            return
        try:
            status = self.get_status()
            trader_state = status.get("v5_state", {}) or {}
            position = trader_state.get("position") or {}
            indicators = trader_state.get("indicators", {}) or {}
            exchange_pos = await self.client.get_position(self.symbol)

            exchange_position_open = False
            exchange_position_side = "NONE"
            exchange_position_qty = 0.0
            exchange_entry_price = 0.0
            exchange_upnl = 0.0
            exchange_leverage = int(self.leverage or DEFAULT_LEVERAGE)

            if exchange_pos:
                amt = float(exchange_pos.get("positionAmt", 0) or 0.0)
                exchange_position_open = abs(amt) > 1e-12
                if exchange_position_open:
                    exchange_position_side = "BUY" if amt > 0 else "SELL"
                    exchange_position_qty = abs(amt)
                    exchange_entry_price = float(exchange_pos.get("entryPrice", 0) or 0.0)
                    exchange_upnl = float(exchange_pos.get("unRealizedProfit", 0) or 0.0)
                    exchange_leverage = int(float(exchange_pos.get("leverage", self.leverage or DEFAULT_LEVERAGE) or (self.leverage or DEFAULT_LEVERAGE)))

            self.state.position_open = exchange_position_open
            self.state.entry_price = exchange_entry_price if exchange_position_open else 0.0
            self.state.unrealized_pnl = exchange_upnl if exchange_position_open else 0.0
            if exchange_leverage > 0:
                self.leverage = exchange_leverage
                self.trader.set_actual_leverage(exchange_leverage)

            account_info = await self.client.get_account_info()
            wallet_balance = float(account_info.get("totalWalletBalance", 0) or 0.0)
            total_margin_balance = float(account_info.get("totalMarginBalance", 1) or 1.0)
            initial_balance = float(getattr(self.state_writer._state.balance, "initial_balance", 0.0) or 0.0)
            if initial_balance <= 0 and wallet_balance > 0:
                initial_balance = wallet_balance
            self.state_writer._state.balance = AccountBalance(
                total_balance=wallet_balance,
                available_balance=float(account_info.get("availableBalance", 0) or 0.0),
                margin_used=float(account_info.get("totalInitialMargin", 0) or 0.0),
                unrealized_pnl=float(account_info.get("totalUnrealizedProfit", 0) or 0.0),
                margin_ratio=float(account_info.get("totalMaintMargin", 0) or 0.0) / total_margin_balance,
                initial_balance=initial_balance,
                timestamp=time.time(),
            )

            omega_display = float(indicators.get("omega", 0.0) or 0.0)
            entry_price = exchange_entry_price if exchange_entry_price > 0 else float(position.get("entry_price", 0.0) or 0.0)
            qty = exchange_position_qty if exchange_position_qty > 0 else float(position.get("entry_qty", 0.0) or 0.0)
            position_sl = float(position.get("stop_loss", 0.0) or 0.0)
            margin_used = 0.0
            if exchange_position_open and entry_price > 0 and qty > 0 and self.leverage > 0:
                margin_used = abs(entry_price * qty) / float(self.leverage)

            trade_totals = 0
            trade_wins = 0
            for t in list(getattr(self.state_writer._state, "trades", []) or []):
                if str(getattr(t, "symbol", "") or "") != self.symbol:
                    continue
                trade_totals += 1
                if str(getattr(t, "outcome", "") or "").lower() == "tp":
                    trade_wins += 1

            snap = AgentSnapshot(
                symbol=self.symbol,
                ready=bool(status.get("ready", False)),
                bar_count=int(status.get("bar_count", 0) or 0),
                price=float(status.get("last_price", 0.0) or 0.0),
                price_change_percent=float(status.get("price_change_percent", 0.0) or 0.0),
                price_change_pct=float(status.get("price_change_percent", 0.0) or 0.0),
                omega=omega_display,
                kappa=0.0,
                position_open=exchange_position_open,
                position_side=exchange_position_side,
                position_entry=entry_price,
                position_qty=qty,
                position_pnl=self.state.unrealized_pnl,
                position_sl=position_sl,
                leverage=int(self.leverage or DEFAULT_LEVERAGE),
                margin_used=margin_used,
                last_signal="V5",
                last_reject_reason=str(getattr(self, "_last_filter_reject_reason", "") or ""),
                v5_state=trader_state,
                cooldown_active=False,
                consecutive_sl=0,
                total_trades=trade_totals,
                winning_trades=trade_wins,
                timestamp=time.time(),
            )
            self.state_writer.update_agent(snap)
            self.state_writer.flush()
            self._logger.info(
                "[%s] Post-trade exchange sync complete: %s pos_open=%s entry=%.8f upnl=%.4f",
                self.symbol,
                reason,
                exchange_position_open,
                entry_price,
                self.state.unrealized_pnl,
            )
        except Exception as e:
            self._logger.warning("[%s] Post-trade exchange sync failed (%s): %s", self.symbol, reason, e)

    async def _get_protective_orders(self) -> list[dict[str, Any]]:
        open_orders = await self.client.get_open_orders(self.symbol)
        open_algo_orders = await self.client.get_open_algo_orders(self.symbol)
        protective_orders = [
            o for o in open_orders
            if self._is_stop_like_order(o) or str(o.get("type", "")).upper() == "TAKE_PROFIT_MARKET"
        ]
        protective_orders.extend(
            o for o in open_algo_orders
            if self._is_stop_like_order(o) or str(o.get("type", o.get("orderType", o.get("algoType", ""))) or "").upper() == "TAKE_PROFIT_MARKET"
        )
        return protective_orders

    async def _cancel_orders(self, *, context: str, scope: str) -> None:
        if not self.client or self.dry_run:
            return
        scope0 = str(scope or "").strip().lower()
        if scope0 == "all":
            await self.client.cancel_all_orders(self.symbol)
            return
        open_orders = await self.client.get_open_orders(self.symbol)
        open_algo_orders = await self.client.get_open_algo_orders(self.symbol)
        protective_open = [
            o for o in open_orders
            if self._is_stop_like_order(o) or str(o.get("type", "")).upper() == "TAKE_PROFIT_MARKET"
        ]
        protective_algo = [
            o for o in open_algo_orders
            if self._is_stop_like_order(o) or str(o.get("type", o.get("orderType", o.get("algoType", ""))) or "").upper() == "TAKE_PROFIT_MARKET"
        ]
        for o in protective_open:
            order_id = int(o.get("orderId", 0) or 0)
            coid = str(o.get("clientOrderId", "") or "")
            try:
                await self.client.cancel_order(
                    symbol=self.symbol,
                    order_id=order_id if order_id > 0 else None,
                    client_order_id=coid or None,
                )
            except Exception as e:
                self._logger.warning("[%s] cancel protective open order failed (%s): %s", self.symbol, context, e)
        for o in protective_algo:
            algo_id = int(o.get("algoId", 0) or 0)
            client_algo_id = str(o.get("clientAlgoId", "") or "")
            try:
                await self.client.cancel_algo_order(
                    symbol=self.symbol,
                    algo_id=algo_id if algo_id > 0 else None,
                    client_algo_id=client_algo_id or None,
                )
            except Exception as e:
                self._logger.warning("[%s] cancel protective algo order failed (%s): %s", self.symbol, context, e)

    def _order_type_upper(self, order: dict) -> str:
        return str(order.get("type", order.get("orderType", "")) or "").upper()

    def _is_stop_like_order(self, order: dict[str, Any]) -> bool:
        order_type = str(order.get("type", order.get("orderType", order.get("algoType", ""))) or "").upper()
        strategy_type = str(order.get("strategyType", order.get("stopType", order.get("workingType", ""))) or "").upper()
        orig_type = str(order.get("origType", order.get("planType", "")) or "").upper()
        trigger_price = float(order.get("stopPrice", order.get("triggerPrice", 0.0)) or 0.0)
        if order_type in {"STOP_MARKET", "STOP", "STOP_LOSS", "STOP_LOSS_MARKET"}:
            return True
        if orig_type in {"STOP_MARKET", "STOP", "STOP_LOSS", "STOP_LOSS_MARKET"}:
            return True
        if order_type == "CONDITIONAL" and trigger_price > 0:
            return True
        if strategy_type in {"STOP", "STOP_MARKET", "STOP_LOSS", "STOP_LOSS_MARKET"}:
            return True
        return False

    def _has_matching_stop_order(
        self,
        orders: list[dict[str, Any]],
        *,
        side: str,
        position_side: str,
        stop_price: float,
        quantity: float,
    ) -> bool:
        side_upper = str(side or "").upper()
        position_side_upper = str(position_side or "").upper()
        for order in orders:
            if not self._is_stop_like_order(order):
                continue
            order_side = str(order.get("side", "") or "").upper()
            order_position_side = str(order.get("positionSide", "") or "").upper()
            if order_side and order_side != side_upper:
                continue
            if order_position_side and order_position_side != position_side_upper:
                continue
            order_stop = float(order.get("stopPrice", order.get("triggerPrice", 0.0)) or 0.0)
            if stop_price > 0 and order_stop > 0:
                if abs(order_stop - float(stop_price)) > max(1e-8, abs(float(stop_price)) * 0.003):
                    continue
            order_qty = float(order.get("origQty", order.get("quantity", order.get("qty", 0.0))) or 0.0)
            if quantity > 0 and order_qty > 0:
                if abs(order_qty - float(quantity)) > max(1e-8, abs(float(quantity)) * 0.05):
                    continue
            return True
        return False

    async def _ensure_protective_stop(
        self,
        *,
        position_side: str,
        exchange_qty: float,
        stop_loss: float,
        protective_orders: list[dict[str, Any]] | None = None,
        restore_cooldown_s: float | None = None,
        force: bool = False,
    ) -> bool:
        if not self.client or self.dry_run:
            return True
        position_side_upper = str(position_side or "").upper()
        if position_side_upper not in {"LONG", "SHORT"}:
            return False
        if exchange_qty <= 1e-12 or stop_loss <= 0:
            return False
        orders = protective_orders if protective_orders is not None else await self._get_protective_orders()
        sl_side = "SELL" if position_side_upper == "LONG" else "BUY"
        has_stop = self._has_matching_stop_order(
            orders,
            side=sl_side,
            position_side=position_side_upper,
            stop_price=stop_loss,
            quantity=exchange_qty,
        )
        if has_stop:
            return True
        cooldown_s = float(restore_cooldown_s if restore_cooldown_s is not None else float(os.environ.get("PROTECTIVE_RESTORE_COOLDOWN_S", "180") or 180))
        last_restore_ts = float(getattr(self, "_last_protective_restore_ts", 0.0) or 0.0)
        if (not force) and (time.time() - last_restore_ts) < cooldown_s:
            self._logger.warning(
                "[%s] Protective stop restore skipped by cooldown remaining=%.1fs",
                self.symbol,
                max(0.0, cooldown_s - (time.time() - last_restore_ts)),
            )
            return False
        sl_coid = ""
        try:
            sl_coid = self._make_client_order_id("S")
        except Exception:
            sl_coid = ""
        sl_order = await self.client.place_stop_market_order(
            symbol=self.symbol,
            side=sl_side,
            quantity=exchange_qty,
            stop_price=stop_loss,
            position_side=position_side_upper,
            client_order_id=sl_coid,
        )
        if sl_order.error:
            self._logger.error(
                "[%s] Failed to restore protective STOP_MARKET order: %s",
                self.symbol,
                sl_order.error,
            )
            return False
        self._last_protective_restore_ts = time.time()
        self._logger.warning(
            "[%s] Protective STOP_MARKET restored: id=%s qty=%.8f stop=%.8f",
            self.symbol,
            sl_order.order_id,
            exchange_qty,
            stop_loss,
        )
        return True

    async def _cleanup_residual_protective_orders(self, *, context: str, expect_position_open: bool) -> None:
        try:
            pos = await self.client.get_position(self.symbol)
            protective_orders = await self._get_protective_orders()
            has_position = bool(pos and abs(float(pos.get("positionAmt", 0.0) or 0.0)) > 1e-12)
            max_protective = int(float(os.environ.get("MAX_PROTECTIVE_ORDERS_PER_SYMBOL", "40") or 40))
            excessive_protective = bool(max_protective > 0 and len(protective_orders) > max_protective)
            if not protective_orders:
                self.state.position_open = has_position
                if not has_position:
                    self.state.entry_price = 0.0
                    self.state.unrealized_pnl = 0.0
                return
            if expect_position_open and has_position and not excessive_protective:
                self._logger.info(
                    "[%s] Protective-order check after %s: %d active protective orders kept with live position.",
                    self.symbol,
                    context,
                    len(protective_orders),
                )
                self.state.position_open = True
                self.state.entry_price = float(pos.get("entryPrice", self.state.entry_price) or self.state.entry_price)
                self.state.unrealized_pnl = float(pos.get("unRealizedProfit", 0) or 0.0)
                return
            self._logger.warning(
                "[%s] Residual protective orders detected after %s: count=%d exchange_position_open=%s. Forcing cleanup.",
                self.symbol,
                context,
                len(protective_orders),
                has_position,
            )
            await self._cancel_orders(context=context, scope="protective_only")
            pos_after = await self.client.get_position(self.symbol)
            has_position_after = bool(pos_after and abs(float(pos_after.get("positionAmt", 0.0) or 0.0)) > 1e-12)
            if has_position_after and pos_after:
                try:
                    amt = float(pos_after.get("positionAmt", 0.0) or 0.0)
                    qty = abs(amt)
                    entry_price = float(pos_after.get("entryPrice", 0.0) or 0.0)
                    position_side = str(pos_after.get("positionSide", "BOTH") or "BOTH").upper()
                    if position_side == "BOTH":
                        position_side = "LONG" if amt > 0 else "SHORT"
                    close_side = "SELL" if amt > 0 else "BUY"
                    stop_loss = 0.0
                    try:
                        p0 = getattr(self.trader, "_position", None)
                        stop_loss = float(getattr(p0, "stop_loss", 0.0) or 0.0) if p0 else 0.0
                    except Exception:
                        stop_loss = 0.0
                    if stop_loss <= 0 and entry_price > 0 and self.leverage > 0:
                        evt_side = "LONG" if amt > 0 else "SHORT"
                        zl_sl, _, _ = self._calc_dynamic_zero_liq_stop(entry_price, evt_side, self.leverage)
                        stop_loss = float(zl_sl)
                    if qty > 0 and stop_loss > 0:
                        sl_coid = ""
                        try:
                            sl_coid = self._make_client_order_id("S")
                        except Exception:
                            sl_coid = ""
                        sl_order = await self.client.place_stop_market_order(
                            symbol=self.symbol,
                            side=close_side,
                            quantity=qty,
                            stop_price=stop_loss,
                            position_side=position_side,
                            client_order_id=sl_coid,
                        )
                        if sl_order.error:
                            self._logger.error("[%s] Protective-order restore after cleanup failed: %s", self.symbol, sl_order.error)
                        else:
                            self._logger.warning(
                                "[%s] Protective-order restored after cleanup: id=%s qty=%.8f stop=%.8f",
                                self.symbol,
                                sl_order.order_id,
                                qty,
                                stop_loss,
                            )
                except Exception as e:
                    self._logger.warning("[%s] Protective-order restore after cleanup failed: %s", self.symbol, e)
            protective_after = await self._get_protective_orders()
            if protective_after:
                self._logger.error(
                    "[%s] Protective-order cleanup incomplete after %s: remaining=%d",
                    self.symbol,
                    context,
                    len(protective_after),
                )
            self.state.position_open = has_position_after
            if has_position_after and pos_after:
                self.state.entry_price = float(pos_after.get("entryPrice", self.state.entry_price) or self.state.entry_price)
                self.state.unrealized_pnl = float(pos_after.get("unRealizedProfit", 0) or 0.0)
            else:
                self.state.entry_price = 0.0
                self.state.unrealized_pnl = 0.0
        except Exception as e:
            self._logger.warning("[%s] Protective-order cleanup check failed after %s: %s", self.symbol, context, e)

    def _calc_dynamic_zero_liq_stop(self, entry_price: float, side: str, leverage: float | None = None) -> tuple[float, float, float]:
        effective_leverage = float(leverage or self.leverage or 0.0)
        margin_loss_cap = self.trader.get_current_max_loss_pct(effective_leverage if effective_leverage > 0 else None)
        side_upper = str(side or "").upper()
        side_enum = Side.LONG if side_upper == "LONG" else Side.SHORT
        stop_price = self.trader.get_dynamic_stop_limit(
            float(entry_price),
            side_enum,
            effective_leverage if effective_leverage > 0 else None,
        )
        distance = abs(float(entry_price) - float(stop_price))
        return float(stop_price), float(distance), float(margin_loss_cap)

    async def initialize(self, historical_klines: list[dict], trend_klines_1h: list[dict] | None = None) -> None:
        """Initialize by feeding historical klines into V4LiveTrader."""
        self._logger.info("[%s] Initializing V5 agent", self.symbol)

        if historical_klines:
            last_bar = self._kline_to_bar(historical_klines[-1])
            self.state.last_price = last_bar.close
            self.state.prev_price = last_bar.close
            try:
                self._last_closed_kline_start_ms = int(historical_klines[-1].get("timestamp", 0) or 0)
            except Exception:
                self._last_closed_kline_start_ms = 0

        # Feed historical klines
        for kline in historical_klines:
            kk = dict(kline)
            if "feed_source" not in kk:
                kk["feed_source"] = "rest_init"
            bar = self._kline_to_bar(kk)
            self._record_live_feed_bar(kk, bar)
            self.trader.on_bar(bar)

        if trend_klines_1h:
            trend_bars = [self._kline_to_bar(kline) for kline in trend_klines_1h]
            self.trader.seed_trend_bars_1h(trend_bars)

        self._historical_loaded = True
        self._logger.info(
            "[%s] Initialized with %d historical bars and %d trend 1h bars, ready=%s",
            self.symbol,
            len(historical_klines),
            len(trend_klines_1h or []),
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

    def _record_live_feed_bar(self, kline: dict, bar: Bar) -> None:
        """Record the closed bar that fed trader.on_bar(). Writes to TWO destinations:

        1) Legacy capture path (V5_LIVE_FEED_RECORD_DIR), if set — back-compat.
        2) Daily Track-A recording (default ON; disable via V5_LIVE_INPUT_RECORDING=0).
           Path:    outputs/live_input_recording/<UTC_DATE>/<SYMBOL>.jsonl
           Fields:  received_ts / kline_start_ms / kline_close_ms / OHLCV / turnover /
                    is_closed / source / raw_payload
           per docs/STRATEGY_CHAIN_CONTRACT.md §2.1.

        Recording is OBSERVABILITY ONLY. Any IO failure is swallowed; never blocks trading.
        """
        try:
            ts_ms = int(kline.get("timestamp", kline.get("t", 0)) or 0)
        except Exception:
            ts_ms = 0
        if ts_ms <= 0:
            return

        # --- (1) Legacy recording (back-compat) ---
        p = self._live_feed_record_path
        if p is not None:
            try:
                payload_legacy = {
                    "event_type": "bar",
                    "symbol": str(self.symbol or "").upper(),
                    "timestamp": int(ts_ms),
                    "open": float(bar.open),
                    "high": float(bar.high),
                    "low": float(bar.low),
                    "close": float(bar.close),
                    "volume": float(bar.volume),
                    "close_time": int(kline.get("close_time", 0) or 0),
                    "source": str(kline.get("feed_source") or kline.get("_source") or "ws"),
                }
                with open(p, "a", encoding="utf-8") as f:
                    f.write(json.dumps(payload_legacy, ensure_ascii=False) + "\n")
            except Exception:
                pass

        # --- (2) Daily Track-A recording (STRATEGY_CHAIN_CONTRACT §2.1) ---
        flag = str(os.environ.get("V5_LIVE_INPUT_RECORDING", "1") or "1").strip().lower()
        if flag in {"0", "false", "no", "off"}:
            return
        try:
            utc_date = time.strftime("%Y-%m-%d", time.gmtime(ts_ms / 1000.0))
            sym_upper = str(self.symbol or "").upper()
            override_dir = str(os.environ.get("V5_LIVE_INPUT_RECORDING_DIR", "") or "").strip()
            if override_dir:
                rec_root = Path(override_dir)
                if not rec_root.is_absolute():
                    rec_root = Path(__file__).resolve().parent / rec_root
            else:
                rec_root = Path(__file__).resolve().parent / "outputs" / "live_input_recording"
            target = rec_root / utc_date / f"{sym_upper}.jsonl"
            target.parent.mkdir(parents=True, exist_ok=True)
            payload_daily = {
                "received_ts": int(time.time() * 1000),
                "kline_start_ms": int(ts_ms),
                "kline_close_ms": int(kline.get("close_time", 0) or 0),
                "symbol": sym_upper,
                "open": float(bar.open),
                "high": float(bar.high),
                "low": float(bar.low),
                "close": float(bar.close),
                "volume": float(bar.volume),
                "turnover": float(kline.get("quote_volume", kline.get("q", 0)) or 0),
                "is_closed": True,
                "source": str(kline.get("feed_source") or kline.get("_source") or "ws"),
                "raw_payload": kline,
            }
            with open(target, "a", encoding="utf-8") as f:
                f.write(json.dumps(payload_daily, ensure_ascii=False, default=str) + "\n")
        except Exception as _e:
            try:
                logger.warning("[%s] live_input_recording write failed: %s", self.symbol, _e)
            except Exception:
                pass

    async def on_kline(self, symbol: str, kline: dict) -> None:
        """Process a new kline bar from WebSocket."""
        if symbol.upper() != self.symbol:
            return
        self._ws_last_msg_ts = time.time()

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
        ts_ms = 0
        try:
            ts_ms = int(kline.get("timestamp", kline.get("t", 0)) or 0)
        except Exception:
            ts_ms = 0
        try:
            self._ws_last_closed_close_time_ms = int(kline.get("close_time", 0) or 0)
        except Exception:
            pass
        last_ms = int(self._last_closed_kline_start_ms or 0)
        if ts_ms and last_ms:
            if ts_ms == last_ms:
                self._ws_dup_count += 1
                self._ws_last_anomaly_ts = time.time()
                return
            if ts_ms < last_ms:
                self._ws_late_count += 1
                self._ws_last_anomaly_ts = time.time()
                self._logger.warning(
                    "[%s] WS late/out-of-order closed kline dropped: ts_ms=%d < last_ms=%d",
                    self.symbol,
                    ts_ms,
                    last_ms,
                )
                return
            expected = last_ms + self._kline_interval_ms
            if ts_ms > expected:
                gap_bars = max(0, int((ts_ms - expected) // self._kline_interval_ms))
                self._ws_gap_count += 1
                self._ws_gap_bars_total += gap_bars
                self._ws_last_gap_bars = gap_bars
                self._ws_last_gap_from_ms = expected
                self._ws_last_gap_to_ms = ts_ms
                self._ws_last_anomaly_ts = time.time()
                self._logger.warning(
                    "[%s] WS gap detected: last_ms=%d expected=%d got=%d gap_bars=%d",
                    self.symbol,
                    last_ms,
                    expected,
                    ts_ms,
                    gap_bars,
                )
                try:
                    if (not self.dry_run) and gap_bars and gap_bars <= 6 and (time.time() - float(self._last_fallback_poll_ts or 0.0)) >= 20.0:
                        self._last_fallback_poll_ts = time.time()
                        fill_end = ts_ms - 1
                        kl = await self.client.get_klines(self.symbol, interval="3m", limit=min(10, gap_bars + 2), startTime=expected, endTime=fill_end)
                        for kk in kl:
                            kk = dict(kk)
                            kk["is_closed"] = True
                            kk["feed_source"] = "rest_backfill"
                            if int(kk.get("timestamp", 0) or 0) < ts_ms:
                                await self.on_kline(self.symbol, kk)
                except Exception as e:
                    self._logger.warning("[%s] WS gap backfill failed: %s", self.symbol, e)

        bar = self._kline_to_bar(kline)
        try:
            self._last_closed_kline_start_ms = ts_ms or int(kline.get("timestamp", kline.get("t", 0)) or 0)
        except Exception:
            pass
        # Calculate price change from previous close to current close
        if self.state.prev_price > 0:
            self.state.price_change_percent = ((bar.close - self.state.prev_price) / self.state.prev_price) * 100
            self._logger.debug("[%s] Closed bar price updated: %.2f -> %.2f (change: %.2f%%)", self.symbol, self.state.prev_price, bar.close, self.state.price_change_percent)
        else:
            self._logger.debug("[%s] Initial closed bar price set: %.2f", self.symbol, bar.close)
        # Update previous price for next calculation
        self.state.prev_price = bar.close
        self.state.last_price = bar.close
        prev_pending_bar = getattr(self.trader, "_pending_signal_bar", -1)
        prev_pending_side = getattr(self.trader, "_pending_signal_side", None)
        self._record_live_feed_bar(kline, bar)
        events = self.trader.on_bar(bar)
        try:
            self._ws_recent_closed.append({
                "ts_ms": int(self._last_closed_kline_start_ms or 0),
                "close_time_ms": int(self._ws_last_closed_close_time_ms or 0),
                "o": float(bar.open),
                "h": float(bar.high),
                "l": float(bar.low),
                "c": float(bar.close),
                "v": float(bar.volume),
            })
        except Exception:
            pass
        self.state.last_events = [evt.to_dict() for evt in events]
        self.state.position_open = self.trader.has_position

        if self.state_writer:
            from dashboard.state import SignalRecord
            omega = getattr(self.trader, "_cur_omega", 0.0)
            bar_idx = getattr(self.trader, "_bar_idx", 0)
            pending_signal_bar = getattr(self.trader, "_pending_signal_bar", -1)
            pending_signal_side = getattr(self.trader, "_pending_signal_side", None)
            if pending_signal_side and pending_signal_bar == bar_idx:
                signal = SignalRecord(
                    timestamp=time.time(),
                    symbol=self.symbol,
                    signal_type="V5",
                    side=str(getattr(pending_signal_side, "value", pending_signal_side)),
                    omega=omega,
                    entry_price=bar.close,
                    action="pending",
                    reject_reason=f"Waiting for {getattr(self.trader, 'confirm_bars', 0)} confirm bars",
                    signal_tier=getattr(self.trader, "signal_tier", ""),
                )
                self.state_writer.record_signal(signal)
                self.state_writer.flush()

            has_open = any(
                getattr(evt, "event", None) in (EventType.OPEN_LONG, EventType.OPEN_SHORT)
                for evt in events
            )
            if prev_pending_bar >= 0 and pending_signal_bar < 0 and (not has_open):
                reason = str(getattr(self.trader, "_last_open_block_reason", "") or "ConfirmOpenFailed")
                signal = SignalRecord(
                    timestamp=time.time(),
                    symbol=self.symbol,
                    signal_type="V5",
                    side=str(getattr(prev_pending_side, "value", prev_pending_side) or ""),
                    omega=omega,
                    entry_price=bar.close,
                    action="rejected",
                    reject_reason=reason,
                    signal_tier=getattr(self.trader, "signal_tier", ""),
                )
                self.state_writer.record_signal(signal)
                self.state_writer.flush()

            filter_reason = str(getattr(self.trader, "_last_open_block_reason", "") or "")
            if (
                filter_reason
                and (not has_open)
                and pending_signal_bar < 0
                and (not self.trader.has_position)
                and (not filter_reason.startswith("Cooldown_Period_Active"))
                and filter_reason not in {"AlreadyHasPosition", "NoSide"}
            ):
                now_ts = time.time()
                if (
                    filter_reason != self._last_filter_reject_reason
                    or (now_ts - float(self._last_filter_reject_ts or 0.0)) >= 900.0
                ):
                    self._last_filter_reject_reason = filter_reason
                    self._last_filter_reject_ts = now_ts
                    signal = SignalRecord(
                        timestamp=now_ts,
                        symbol=self.symbol,
                        signal_type="V5",
                        side="",
                        omega=omega,
                        entry_price=bar.close,
                        action="filtered",
                        reject_reason=filter_reason,
                        signal_tier=getattr(self.trader, "signal_tier", ""),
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
            EventType.CLOSE_DRAWDOWN_TP,
            EventType.CLOSE_BTC_REVERSAL,
            EventType.CLOSE_LOGIC_KILL,
            EventType.CLOSE_TIME_DECAY,
        ):
            await self._handle_close(evt)
        elif evt.event in (EventType.REDUCE_BTC_REVERSAL, EventType.REDUCE_PRINCIPAL_OUT):
            await self._handle_reduce(evt)
        elif evt.event == EventType.TRAIL_UPDATE:
            self._logger.info(
                "[%s] Trailing stop updated: new_stop=%.8f best_r=%.2f",
                self.symbol,
                evt.new_trail_stop,
                evt.best_r,
            )
            try:
                evt_side = _evt_side_value(evt)
                src = str(getattr(evt, "instruction_source", "") or "").strip()
                audit_id = str(getattr(evt, "audit_id", "") or "").strip()
                reason = f"src={src or 'strategy'}|new_stop={float(getattr(evt,'new_trail_stop',0.0) or 0.0):.8f}|best_r={float(getattr(evt,'best_r',0.0) or 0.0):.2f}"
                if audit_id:
                    reason = f"{reason}|audit_id={audit_id}"
                self._record_execution_event(
                    stage="trail",
                    event="TRAIL_UPDATE",
                    reason=reason,
                    side=str(evt_side or ""),
                )
            except Exception:
                pass
            # Update trailing stop on exchange
            if not self.dry_run and self.state.position_open:
                try:
                    audit_id = str(getattr(evt, "audit_id", "") or "").strip()
                    src0 = str(getattr(evt, "instruction_source", "") or "").strip().lower()
                    is_hermes = src0 in {"hermes_stoploss", "hermes_takeprofit"}
                    # Cancel existing stop orders (main SL and zero_liquidation SL)
                    await self._cancel_orders(context="TRAIL_UPDATE", scope="protective_only")
                    # Place new stop order with updated stop price
                    evt_side = _evt_side_value(evt)
                    sl_side = "SELL" if evt_side == "LONG" else "BUY"
                    position_side = evt_side
                    # Get current position quantity
                    pos = await self.client.get_position(self.symbol)
                    if pos:
                        amt = float(pos.get("positionAmt", 0) or 0)
                        sl_qty = abs(amt)
                        if sl_qty > 0:
                            # Place main trailing stop
                            sl_coid = ""
                            try:
                                sl_coid = self._make_client_order_id("S")
                            except Exception:
                                sl_coid = ""
                            sl_order = await self.client.place_stop_market_order(
                                symbol=self.symbol,
                                side=sl_side,
                                quantity=sl_qty,
                                stop_price=float(evt.new_trail_stop),
                                position_side=position_side,
                                client_order_id=sl_coid,
                            )
                            if sl_order.error:
                                self._logger.error(
                                    "[%s] Failed to update trailing stop: %s", self.symbol, sl_order.error
                                )
                                try:
                                    await self._ensure_protective_stop(
                                        position_side=str(position_side or ""),
                                        exchange_qty=float(sl_qty or 0.0),
                                        stop_loss=float(evt.new_trail_stop),
                                        protective_orders=None,
                                        force=True,
                                    )
                                except Exception:
                                    pass
                                if audit_id and is_hermes:
                                    self._record_execution_event(
                                        stage="hermes",
                                        event="STOP_ACK_FAILED" if src0 == "hermes_stoploss" else "TP_STOP_ACK_FAILED",
                                        reason=f"audit_id={audit_id}|err={sl_order.error}",
                                        side=str(evt_side or ""),
                                        client_order_id=str(sl_coid or ""),
                                        order_id=int(getattr(sl_order, "order_id", 0) or 0),
                                    )
                                    try:
                                        if src0 == "hermes_stoploss":
                                            self.trader.mark_hermes_stop_apply_failed(audit_id)
                                        elif src0 == "hermes_takeprofit":
                                            self.trader.mark_hermes_tp_apply_failed(audit_id)
                                    except Exception:
                                        pass
                            else:
                                self._logger.info(
                                    "[%s] Trailing stop updated on exchange: id=%s stop=%.8f",
                                    self.symbol,
                                    sl_order.order_id,
                                    float(evt.new_trail_stop),
                                )
                                if audit_id and is_hermes:
                                    self._record_execution_event(
                                        stage="hermes",
                                        event="STOP_ACK_SUCCESS" if src0 == "hermes_stoploss" else "TP_STOP_ACK_SUCCESS",
                                        reason=f"audit_id={audit_id}|score={float(getattr(evt,'audit_score',0.0) or 0.0):.1f}|step={float(getattr(evt,'audit_step_pct',0.0) or 0.0):.0f}|decision={str(getattr(evt,'audit_decision','') or '')}",
                                        side=str(evt_side or ""),
                                        client_order_id=str(sl_coid or ""),
                                        order_id=int(getattr(sl_order, "order_id", 0) or 0),
                                    )
                                    try:
                                        if src0 == "hermes_stoploss":
                                            self.trader.confirm_hermes_stop_applied(audit_id)
                                        elif src0 == "hermes_takeprofit":
                                            self.trader.confirm_hermes_tp_applied(audit_id)
                                    except Exception:
                                        pass
                    await self._cleanup_residual_protective_orders(context="TRAIL_UPDATE", expect_position_open=True)
                except Exception as e:
                    self._logger.error("[%s] Failed to update trailing stop: %s", self.symbol, e)

    async def _handle_open(self, evt: TradeEvent) -> None:
        """Handle an open event from V4LiveTrader (V5 logic)."""
        evt_side = _evt_side_value(evt)
        symbol_upper = str(self.symbol or "").upper()
        allow_btc_trading = str(os.environ.get("V5_ALLOW_BTC_TRADING", "0") or "0").strip().lower() in {"1", "true", "yes", "y", "on"}
        if (not STRATEGY_PARITY_MODE) and symbol_upper == "BTCUSDT" and (not allow_btc_trading):
            self._logger.warning("[%s] Open blocked: BTC_MASTER_ONLY (BTC is data master only)", self.symbol)
            self.state.position_open = False
            self._record_open_signal(evt, "rejected", "BlockedByConfig:BTC_MASTER_ONLY")
            if not self.dry_run:
                self.trader.abort_open()
            return

        state_dir = Path(getattr(self.state_writer, "_dir", DASHBOARD_STATE_DIR))
        open_allow = None if STRATEGY_PARITY_MODE else _load_open_allow_symbols(state_dir)
        if open_allow is not None:
            sym0 = symbol_upper
            sym1 = symbol_upper.replace("USDT", "")
            if sym0 not in open_allow and sym1 not in open_allow:
                self._logger.warning("[%s] Open blocked: Baseline allowlist", self.symbol)
                self.state.position_open = False
                self._record_open_signal(evt, "rejected", "BlockedByBaselineAllowList")
                if not self.dry_run:
                    self.trader.abort_open()
                return
        if (not STRATEGY_PARITY_MODE) and _disable_new_opens_symbols:
            sym0 = symbol_upper
            sym1 = symbol_upper.replace("USDT", "")
            if sym0 in _disable_new_opens_symbols or sym1 in _disable_new_opens_symbols:
                self._logger.warning("[%s] Open blocked: DISABLE_NEW_OPENS_SYMBOLS", self.symbol)
                self.state.position_open = False
                self._record_open_signal(evt, "rejected", "BlockedByConfig:DISABLE_NEW_OPENS_SYMBOLS")
                if not self.dry_run:
                    self.trader.abort_open()
                return
        if (not STRATEGY_PARITY_MODE) and self.orphan_only:
            self._logger.warning("[%s] Open blocked: orphan_only=1", self.symbol)
            self.state.position_open = False
            self._record_open_signal(evt, "rejected", "BlockedByConfig:ORPHAN_ONLY")
            if not self.dry_run:
                self.trader.abort_open()
            return

        if (not STRATEGY_PARITY_MODE) and DISABLE_NEW_OPENS:
            self._logger.warning("[%s] Open blocked: DISABLE_NEW_OPENS=1", self.symbol)
            self.state.position_open = False
            self._record_open_signal(evt, "rejected", "BlockedByConfig:DISABLE_NEW_OPENS")
            if not self.dry_run:
                self.trader.abort_open()
            return
        if (not STRATEGY_PARITY_MODE) and self.event_mode in {"PANIC_EXIT", "REDUCE_ONLY"}:
            self._logger.warning("[%s] Open blocked by event mode: %s", self.symbol, self.event_mode)
            self.state.position_open = False
            self._record_open_signal(evt, "rejected", f"BlockedByEventMode:{self.event_mode}")
            if not self.dry_run:
                self.trader.abort_open()
            return
        if (not STRATEGY_PARITY_MODE) and self.event_mode == "FORCE_LONG" and evt_side != "LONG":
            self._logger.warning("[%s] Short open blocked by event mode FORCE_LONG", self.symbol)
            self.state.position_open = False
            self._record_open_signal(evt, "rejected", "BlockedByEventMode:FORCE_LONG")
            if not self.dry_run:
                self.trader.abort_open()
            return
        if (not STRATEGY_PARITY_MODE) and self.event_mode == "FORCE_SHORT" and evt_side != "SHORT":
            self._logger.warning("[%s] Long open blocked by event mode FORCE_SHORT", self.symbol)
            self.state.position_open = False
            self._record_open_signal(evt, "rejected", "BlockedByEventMode:FORCE_SHORT")
            if not self.dry_run:
                self.trader.abort_open()
            return

        allow_tiers = str(os.environ.get("OPEN_ALLOW_TIERS", "SAB") or "SAB").strip().upper()
        dream_signal_tier = str(getattr(self.trader, "signal_tier", "") or "").strip().upper()
        allowed: set[str]
        if allow_tiers == "S":
            allowed = {"S"}
        elif allow_tiers == "SA":
            allowed = {"S", "A"}
        else:
            allowed = {"S", "A", "B"}
        if (not STRATEGY_PARITY_MODE) and dream_signal_tier and dream_signal_tier not in allowed:
            self._logger.warning(
                "[%s] Open blocked by OPEN_ALLOW_TIERS=%s (tier=%s)",
                self.symbol,
                allow_tiers,
                dream_signal_tier,
            )
            self.state.position_open = False
            self._record_open_signal(evt, "rejected", f"BlockedByConfig:OPEN_ALLOW_TIERS:{allow_tiers}:tier={dream_signal_tier}")
            if not self.dry_run:
                self.trader.abort_open()
            return

        self.state.entry_price = evt.entry_price
        self.state.entry_omega = float(getattr(evt, "omega", 0.0) or getattr(self.trader, "_cur_omega", 0.0) or 0.0)
        # NOTE: position_open is set to True ONLY after successful order placement (not here)

        is_btc_symbol = symbol_upper == "BTCUSDT"
        symbol_bias = str(getattr(self.trader, "get_symbol_bias", lambda: "FLAT")() or "FLAT").upper()
        very_strong_countertrend = False
        try:
            very_strong_countertrend = (
                float(getattr(evt, "omega", 0.0) or getattr(self.trader, "_cur_omega", 0.0) or 0.0) >= 4.5
                and symbol_bias in {"STRONG_BULLISH", "STRONG_BEARISH"}
            )
        except Exception:
            very_strong_countertrend = False
        if (not STRATEGY_PARITY_MODE) and (not is_btc_symbol):
            if not BTCDirectionManager.is_master_ready():
                self._record_open_signal(evt, "rejected", "BTC_MASTER_NOT_READY")
                self.trader.abort_open()
                return
            btc_master = BTCDirectionManager.get_master_direction()
            if (not very_strong_countertrend) and btc_master == "MASTER_LONG" and evt_side == "SHORT":
                self._record_open_signal(evt, "rejected", "BTCMasterGate:SHORT")
                self.trader.abort_open()
                return
            if (not very_strong_countertrend) and btc_master == "MASTER_SHORT" and evt_side == "LONG":
                self._record_open_signal(evt, "rejected", "BTCMasterGate:LONG")
                self.trader.abort_open()
                return

        # [GUARD] 检查交易所是否已有持仓
        if not self.dry_run:
            try:
                existing_pos = await self.client.get_position(self.symbol)
                if existing_pos:
                    existing_amt = float(existing_pos.get("positionAmt", 0) or 0)
                    if abs(existing_amt) > 1e-12:
                        existing_side = "LONG" if existing_amt > 0 else "SHORT"
                        new_side = evt_side
                        # [GUARD] 同方向已有持仓 → 拒绝重复开仓
                        if existing_side == new_side:
                            self._logger.warning(
                                "[%s] DUPLICATE_OPEN BLOCKED: Already %s (qty=%.6f) on exchange, skipping",
                                self.symbol, existing_side, abs(existing_amt),
                            )
                            self.state.position_open = True  # 保持与交易所同步
                            self._record_open_signal(
                                evt,
                                "rejected",
                                f"InvalidInstruction:DuplicateOpen exchange already {existing_side} qty={abs(existing_amt):.6f}",
                            )
                            self.trader.abort_open()
                            return
                        # [GUARD] 反向持仓 → 先平掉再开新仓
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
                                await self._cancel_orders(context="REVERSE_CLOSE", scope="protective_only")
                            except Exception as e:
                                self._logger.warning("[%s] cancel protective before reverse close: %s", self.symbol, e)
                            close_coid = ""
                            try:
                                close_coid = self._make_client_order_id("C")
                            except Exception:
                                close_coid = ""
                            close_order = await self.client.close_position(self.symbol, client_order_id=close_coid)
                            if close_order and close_order.error:
                                self._logger.error(
                                    "[%s] REVERSE_CLOSE failed: %s, aborting new open",
                                    self.symbol, close_order.error,
                                )
                                self.state.position_open = False
                                self._record_open_signal(evt, "rejected", f"ReverseCloseFailed:{close_order.error}")
                                self.trader.abort_open()
                                return
                            if close_order is None:
                                self._logger.warning(
                                    "[%s] REVERSE_CLOSE found no closeable exchange position after cancel_all, aborting new open for safety",
                                    self.symbol,
                                )
                                self.state.position_open = False
                                self._record_open_signal(evt, "rejected", "ReverseCloseNoPosition")
                                self.trader.abort_open()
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
                                _open_coid = str(getattr(self, "_last_open_client_order_id", "") or "").strip()
                                _close_coid = str(getattr(close_order, "client_order_id", "") or close_coid or "").strip()
                                missing: list[str] = []
                                if not _open_coid:
                                    missing.append("open_client_order_id")
                                if not _close_coid:
                                    missing.append("close_client_order_id")
                                if float(entry_price or 0.0) <= 0 or float(close_qty or 0.0) <= 0:
                                    missing.append("open_fill")
                                if float(close_qty or 0.0) <= 0:
                                    missing.append("close_fill")
                                trade = TradeRecord(
                                    signal_id=_close_coid or f"reverse_{self.symbol}_{int(time.time() * 1000)}",
                                    position_lifecycle_id=str(_open_coid or ""),
                                    order_id=int(getattr(close_order, "order_id", 0) or 0),
                                    client_order_id=_close_coid,
                                    open_client_order_id=str(_open_coid or ""),
                                    close_client_order_id=_close_coid,
                                    close_fill_ts=time.time(),
                                    close_fill_price=float(self.state.last_price or evt.entry_price),
                                    close_fill_qty=float(close_qty or 0.0),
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
                                    invalid_for_parity=bool(missing),
                                    invalid_reason=_compose_parity_invalid_reason("reverse_close", missing),
                                )
                                self.state_writer.record_trade(trade)
                                self.state_writer.flush()
            except Exception as e:
                self._logger.error(
                    "[%s] ABORTING OPEN: Failed to check existing position: %s. Cannot safely open without knowing exchange state.",
                    self.symbol, e,
                )
                self.state.position_open = False
                self._record_open_signal(evt, "rejected", f"ExchangePositionCheckFailed:{e}")
                self.trader.abort_open()
                return
        if self.dry_run:
            self._logger.info(
                "[%s] DRY RUN: Would open %s @ %.8f (SL=%.8f)",
                self.symbol,
                evt.side,
                evt.entry_price,
                evt.stop_loss,
            )
            self._record_open_signal(evt, "rejected", "DryRun")
            return
        try:
            balance = await self.client.get_usdt_balance()

            entry_price = float(evt.entry_price or 0.0)
            if entry_price <= 0:
                self._logger.error("[%s] Invalid entry_price=%.8f, not opening", self.symbol, entry_price)
                self._record_open_signal(evt, "rejected", f"InvalidEntryPrice:{entry_price}")
                self.trader.abort_open()
                return

            stop_loss = float(evt.stop_loss or 0.0)
            stop_distance = abs(entry_price - stop_loss)
            if stop_distance < 1e-12:
                self._logger.error("[%s] Stop distance too small, not opening", self.symbol)
                self._record_open_signal(evt, "rejected", f"StopDistanceTooSmall:{stop_distance}")
                self.trader.abort_open()
                return

            grm_enabled = bool((not STRATEGY_PARITY_MODE) and LIVE_ENABLE_GRM and (not PURE_EXECUTOR_MODE))
            grm_notional = 0.0
            grm_leverage = 0
            risk = None
            if grm_enabled:
                try:
                    account_info = await self.client.get_account_info()
                    wallet_balance = float(account_info.get("totalWalletBalance", 0.0) or 0.0)
                except Exception:
                    wallet_balance = 0.0
                try:
                    grm = get_global_risk_manager()
                    if wallet_balance > 0:
                        grm.update_wallet_balance(wallet_balance)
                    try:
                        grm.update_atr(str(self.symbol).upper(), float(getattr(self.trader, "_cur_atr", 0.0) or 0.0))
                    except Exception:
                        pass
                    omega0 = float(getattr(evt, "omega", 0.0) or getattr(self.trader, "_cur_omega", 0.0) or 0.0)
                    risk = grm.check_risk(str(self.symbol).upper(), omega0, float(entry_price))
                    if not getattr(risk, "approved", False):
                        if not PURE_EXECUTOR_MODE:
                            self._record_open_signal(evt, "rejected", f"GlobalRiskManager:{getattr(risk, 'reason', '')}")
                            self.trader.abort_open()
                            return
                    grm_notional = float(getattr(risk, "notional", 0.0) or 0.0)
                    grm_leverage = int(float(getattr(risk, "leverage", 0.0) or 0.0))
                except Exception as e:
                    if not PURE_EXECUTOR_MODE:
                        self._record_open_signal(evt, "rejected", f"GlobalRiskManagerError:{type(e).__name__}")
                        self.trader.abort_open()
                        return
                if not PURE_EXECUTOR_MODE:
                    if LIVE_GRM_LEVERAGE_CAP > 0:
                        grm_leverage = min(int(grm_leverage or 0), int(LIVE_GRM_LEVERAGE_CAP))
                    if LIVE_GRM_NOTIONAL_CAP_USD > 0:
                        grm_notional = min(float(grm_notional or 0.0), float(LIVE_GRM_NOTIONAL_CAP_USD))
                    if grm_leverage <= 0 or grm_notional <= 0:
                        self._record_open_signal(evt, "rejected", "GlobalRiskManager:InvalidSizing")
                        self.trader.abort_open()
                        return

            use_grm_sizing = bool(grm_enabled and grm_leverage > 0 and grm_notional > 0 and getattr(risk, "approved", False))

            target_leverage = int(float(getattr(evt, "target_leverage", 0) or 0) or 0)
            if use_grm_sizing:
                target_leverage = int(grm_leverage)
            if target_leverage > 0:
                self.leverage = target_leverage
            try:
                await self.client.set_leverage(self.symbol, self.leverage)
                self.trader.set_actual_leverage(self.leverage)
                self._logger.info(f"[{self.symbol}] Leverage set to {self.leverage}x")
            except Exception as e:
                self._logger.error(f"[{self.symbol}] set_leverage FAILED: {e}, ABORTING order to prevent wrong leverage!")
                self.state.position_open = False
                self._record_open_signal(evt, "rejected", f"SetLeverageFailed:{e}")
                self.trader.abort_open()
                return

            strategy_notional = float(getattr(evt, "target_notional_usd", 0.0) or 0.0)
            strategy_quantity = float(getattr(evt, "target_quantity", 0.0) or 0.0)
            risk_pct = float(getattr(evt, "position_risk_pct", 0.0) or 0.0)
            risk_budget_usd = (float(balance or 0.0) * risk_pct) if risk_pct > 0 else float(getattr(self, "risk_usd", 0.0) or 0.0)
            if use_grm_sizing:
                strategy_quantity = 0.0
                strategy_notional = float(grm_notional)
            if STRATEGY_PARITY_MODE and strategy_quantity <= 0 and strategy_notional <= 0:
                self._logger.error(
                    "[%s] Parity mode requires explicit strategy sizing instruction, not opening",
                    self.symbol,
                )
                self._record_open_signal(evt, "rejected", "MissingStrategySizingInstruction")
                self.trader.abort_open()
                return
            if strategy_quantity > 0:
                quantity = strategy_quantity
                notional = quantity * entry_price
                risk_budget_usd = stop_distance * quantity
            elif strategy_notional > 0:
                notional = strategy_notional
                quantity = notional / entry_price
                risk_budget_usd = stop_distance * quantity
            elif risk_budget_usd <= 0:
                self._logger.error("[%s] risk_budget_usd is 0; rejecting open", self.symbol)
                self._record_open_signal(evt, "rejected", "RiskBudgetMissing")
                self.trader.abort_open()
                return
            else:
                quantity = risk_budget_usd / stop_distance
                notional = quantity * entry_price
            if not PURE_EXECUTOR_MODE:
                effective_max_notional = float(getattr(self, "max_notional_usd", 0.0) or 0.0)
                try:
                    max_margin = float(os.environ.get("MAX_MARGIN_USD_PER_TRADE", "0") or 0.0)
                except Exception:
                    max_margin = 0.0
                if max_margin > 0 and float(self.leverage or 0) > 0:
                    margin_capped_notional = float(max_margin) * float(self.leverage)
                    if effective_max_notional > 0:
                        effective_max_notional = min(effective_max_notional, margin_capped_notional)
                    else:
                        effective_max_notional = margin_capped_notional
                if effective_max_notional > 0 and notional > float(effective_max_notional) + 1e-12:
                    notional = float(effective_max_notional)
                    quantity = notional / entry_price

            risk_per_unit = stop_distance * quantity
            self._logger.info(
                "[%s] Position sizing: risk_budget=$%.2f (risk_pct=%.4f bal=$%.2f), notional=$%.2f, qty=%.8f, risk_if_stopped=$%.2f",
                self.symbol,
                risk_budget_usd,
                risk_pct,
                float(balance or 0.0),
                notional,
                quantity,
                risk_per_unit,
            )

            try:
                exchange_info = await self.client.get_exchange_info(self.symbol)
                if exchange_info:
                    step_size = 0.0
                    min_qty = 0.0
                    min_notional = 0.0
                    for filter in exchange_info.get("filters", []):
                        if not isinstance(filter, dict):
                            continue
                        if filter.get("filterType") == "LOT_SIZE":
                            step_size = float(filter.get("stepSize", 0.0) or 0.0)
                            min_qty = float(filter.get("minQty", 0.0) or 0.0)
                        elif filter.get("filterType") == "MIN_NOTIONAL":
                            min_notional = float(filter.get("notional", filter.get("minNotional", 0.0)) or 0.0)

                    if step_size > 0:
                        quantity = math.floor(quantity / step_size) * step_size
                    if min_qty > 0 and quantity + 1e-12 < min_qty:
                        quantity = min_qty if step_size <= 0 else math.ceil(min_qty / step_size) * step_size

                    if min_notional > 0:
                        notional_now = quantity * entry_price
                        if notional_now + 1e-12 < min_notional:
                            required_qty = min_notional / entry_price
                            if step_size > 0:
                                required_qty = math.ceil(required_qty / step_size) * step_size
                            if float(getattr(self, "max_notional_usd", 0.0) or 0.0) > 0 and (required_qty * entry_price) > float(self.max_notional_usd) + 1e-9:
                                self._logger.error(
                                    "[%s] MIN_NOTIONAL requires notional=$%.2f but max_notional_usd=$%.2f; rejecting open",
                                    self.symbol,
                                    required_qty * entry_price,
                                    float(self.max_notional_usd),
                                )
                                self._record_open_signal(evt, "rejected", f"MinNotionalTooHigh:{min_notional}")
                                self.trader.abort_open()
                                return
                            quantity = required_qty

                    self._logger.info(
                        "[%s] Quantity after filters: %.8f (minQty=%.8f step=%.8f minNotional=%.2f)",
                        self.symbol,
                        quantity,
                        min_qty,
                        step_size,
                        min_notional,
                    )
            except Exception as e:
                self._logger.warning("[%s] Failed to get exchange info for precision adjustment: %s", self.symbol, e)

            if quantity <= 0:
                self._logger.error("[%s] Quantity is zero or negative, not opening", self.symbol)
                self._record_open_signal(evt, "rejected", f"QuantityInvalid:{quantity}")
                self.trader.abort_open()
                return

            if not PURE_EXECUTOR_MODE:
                max_protective = int(float(os.environ.get("MAX_PROTECTIVE_ORDERS_PER_SYMBOL", "40") or 40))
                if max_protective > 0:
                    try:
                        protective_now = await self._get_protective_orders()
                    except Exception:
                        protective_now = []
                    if len(protective_now) > max_protective:
                        self._logger.warning(
                            "[%s] Open blocked: excessive protective orders before open (count=%d > %d). Forcing cleanup first.",
                            self.symbol,
                            len(protective_now),
                            max_protective,
                        )
                        try:
                            await self._cancel_orders(context="OPEN_PREFLIGHT", scope="protective_only")
                            await asyncio.sleep(0.3)
                        except Exception as e:
                            self._logger.warning("[%s] cancel protective preflight failed: %s", self.symbol, e)
                        try:
                            protective_after = await self._get_protective_orders()
                        except Exception:
                            protective_after = []
                        if len(protective_after) > max_protective:
                            self._record_open_signal(
                                evt,
                                "rejected",
                                f"BlockedByRisk:ExcessiveProtectiveOrders:{len(protective_after)}",
                            )
                            self.trader.abort_open()
                            return

            side = "BUY" if evt_side == "LONG" else "SELL"
            position_side = "LONG" if evt_side == "LONG" else "SHORT"
            self._logger.info(
                "[%s] LIVE: Opening %s, qty=%.6f @ %.8f",
                self.symbol,
                side,
                quantity,
                evt.entry_price,
            )

            open_coid = self._make_client_order_id("O")
            self._record_execution_event(
                stage="signal",
                event="INTENT_CREATED",
                reason="gates_passed_submit_market",
                side=evt_side,
                client_order_id=open_coid,
                position_lifecycle_id=open_coid,
            )
            order = await self.client.place_market_order(
                self.symbol,
                side,
                quantity,
                position_side=position_side,
                client_order_id=open_coid,
            )
            self._last_open_order_id = int(getattr(order, "order_id", 0) or 0)
            self._last_open_client_order_id = str(getattr(order, "client_order_id", "") or open_coid)
            if order.error:
                self._logger.error("[%s] Order failed: %s", self.symbol, order.error)
                self.state.position_open = False
                self._record_open_signal(
                    evt,
                    "rejected",
                    f"OrderFailed:{order.error}",
                    order_id=self._last_open_order_id,
                    client_order_id=self._last_open_client_order_id,
                )
                self.trader.abort_open()
                return

            self._record_execution_event(
                stage="order",
                event="ORDER_SUBMITTED",
                side=evt_side,
                client_order_id=self._last_open_client_order_id,
                order_id=self._last_open_order_id,
                position_lifecycle_id=open_coid,
            )
            self.state.position_open = True
            self.state.entry_price = float(order.avg_price) if order.avg_price else float(evt.entry_price or self.state.entry_price or 0.0)
            self.state.unrealized_pnl = 0.0
            self.trader.set_actual_leverage(self.leverage)
            self._logger.info(
                "[%s] Order filled: id=%s avg_price=%.8f",
                self.symbol,
                order.order_id,
                float(order.avg_price) if order.avg_price else 0,
            )

            try:
                await self._cancel_orders(context="OPEN_POSTFILL", scope="protective_only")
            except Exception as e:
                self._logger.warning("[%s] cancel protective before SL: %s", self.symbol, e)

            sl_side = "SELL" if evt_side == "LONG" else "BUY"
            sl_qty = float(order.executed_qty) if order.executed_qty > 0 else float(quantity)
            self.trader.confirm_open_filled(entry_time=time.time(), quantity=sl_qty)
            self._last_open_fill_ts = time.time()
            self._last_open_fill_price = float(order.avg_price) if float(getattr(order, "avg_price", 0.0) or 0.0) > 0 else float(evt.entry_price or 0.0)
            self._last_open_fill_qty = float(sl_qty or 0.0)
            self._last_order_qty = sl_qty
            self._last_open_ts = time.time()
            self._record_execution_event(
                stage="fill",
                event="ORDER_FILLED",
                side=evt_side,
                reason="market_open",
                client_order_id=self._last_open_client_order_id,
                order_id=self._last_open_order_id,
                position_lifecycle_id=open_coid,
                fill_price=float(self._last_open_fill_price or 0.0),
                fill_qty=float(self._last_open_fill_qty or 0.0),
            )
            try:
                from engine.hermes_entry_audit import maybe_entry_audit
                from engine.alpha_override import BTCDirectionManager

                btc_state = BTCDirectionManager.get_instance()
                symbol_bias0 = self.trader.get_symbol_bias() if getattr(self, "trader", None) else "FLAT"
                now_ts = time.time()
                bar_ts_ms = int(float(getattr(evt, "timestamp", 0.0) or 0.0))
                if 0 < bar_ts_ms < 10_000_000_000:
                    bar_ts_ms *= 1000
                extra = {
                    "instruction_source": str(getattr(evt, "instruction_source", "") or ""),
                    "signal_tier": str(getattr(evt, "signal_tier", "") or ""),
                    "omega": float(getattr(evt, "omega", 0.0) or getattr(self.trader, "_cur_omega", 0.0) or 0.0),
                    "vol_ratio": float(getattr(evt, "vol_ratio", 0.0) or getattr(self.trader, "_cur_vol_ratio", 0.0) or 0.0),
                    "risk_distance": float(getattr(evt, "risk_distance", 0.0) or 0.0),
                    "stop_loss": float(getattr(evt, "stop_loss", 0.0) or 0.0),
                    "btc_trend_bias": str(BTCDirectionManager.get_trend_bias() or "FLAT"),
                    "btc_price": float(getattr(btc_state, "price", 0.0) or 0.0),
                    "btc_ema_50": float(getattr(btc_state, "ema_50", 0.0) or 0.0),
                    "btc_ema_200": float(getattr(btc_state, "ema_200", 0.0) or 0.0),
                    "btc_omega": float(getattr(btc_state, "omega", 0.0) or 0.0),
                    "btc_vol_ratio": float(getattr(btc_state, "vol_ratio", 0.0) or 0.0),
                    "symbol_bias": str(symbol_bias0 or "FLAT"),
                    "h_max_4h": float(getattr(self.trader, "_cur_h_max_4h", 0.0) or 0.0),
                    "l_min_4h": float(getattr(self.trader, "_cur_l_min_4h", 0.0) or 0.0),
                    "order_id": int(self._last_open_order_id or 0),
                    "client_order_id": str(self._last_open_client_order_id or ""),
                    "position_lifecycle_id": str(open_coid or ""),
                }
                maybe_entry_audit(
                    coin=str(self.coin or ""),
                    side=str(evt_side or ""),
                    pos_id=str(open_coid or ""),
                    entry_price=float(self._last_open_fill_price or 0.0),
                    leverage=float(self.leverage or 0.0),
                    bar_ts_ms=int(bar_ts_ms or 0),
                    now_ts=float(now_ts),
                    policy_llm_enabled=str(os.environ.get("V5_HERMES_ENTRY_AUDIT_USE_LLM", "0") or "0").strip().lower() in {"1", "true", "yes", "y", "on"},
                    snapshot_extra=extra,
                )
            except Exception:
                pass
            if (not STRATEGY_PARITY_MODE) and LIVE_ENABLE_GRM and (not PURE_EXECUTOR_MODE):
                try:
                    grm = get_global_risk_manager()
                    px0 = float(self._last_open_fill_price or 0.0)
                    qty0 = float(self._last_open_fill_qty or 0.0)
                    notional0 = float(px0 * qty0) if px0 > 0 and qty0 > 0 else 0.0
                    lev0 = int(self.leverage or 0)
                    margin0 = float(notional0 / float(lev0)) if notional0 > 0 and lev0 > 0 else 0.0
                    omega0 = float(getattr(evt, "omega", 0.0) or getattr(self.trader, "_cur_omega", 0.0) or 0.0)
                    tier0 = str(getattr(evt, "signal_tier", "") or getattr(self.trader, "signal_tier", "") or "").upper() or str(grm.get_tier(omega0))
                    grm.add_position(CoinPosition(
                        symbol=str(self.symbol).upper(),
                        notional=float(notional0),
                        margin=float(margin0),
                        leverage=float(lev0),
                        omega=float(omega0),
                        tier=str(tier0),
                    ))
                except Exception:
                    pass

            try:
                if float(getattr(evt, "stop_loss", 0.0) or 0.0) <= 0.0:
                    self._logger.error("[%s] Missing physical stop_loss on OPEN fill. Emergency closing.", self.symbol)
                    try:
                        self._record_execution_event(
                            stage="order",
                            event="STOP_MISSING",
                            side=evt_side,
                            reason="stop_loss<=0",
                            client_order_id=self._last_open_client_order_id,
                            order_id=self._last_open_order_id,
                            position_lifecycle_id=open_coid,
                        )
                    except Exception:
                        pass
                    try:
                        await self.client.close_position(self.symbol, client_order_id=self._make_client_order_id("C"))
                    except Exception as _ce:
                        self._logger.error("[%s] Emergency close failed after missing stop_loss: %s", self.symbol, _ce)
                    self.state.position_open = False
                    self._record_open_signal(
                        evt,
                        "rejected",
                        "StopLossPlacementFailed:stop_loss_missing",
                        order_id=self._last_open_order_id,
                        client_order_id=self._last_open_client_order_id,
                    )
                    self.trader.force_flatten()
                    self.trader.confirm_flatten_complete()
                    return
                sl_order = await self.client.place_stop_market_order(
                    symbol=self.symbol,
                    side=sl_side,
                    quantity=sl_qty,
                    stop_price=float(evt.stop_loss),
                    position_side=position_side,
                    client_order_id=self._make_client_order_id("S"),
                )
                if sl_order.error:
                    self._logger.error("[%s] Failed to place STOP_MARKET SL: %s", self.symbol, sl_order.error)
                    self._logger.error("[%s] CRITICAL: Position would be unprotected. Closing immediately.", self.symbol)
                    try:
                        await self.client.close_position(self.symbol, client_order_id=self._make_client_order_id("C"))
                    except Exception as _ce:
                        self._logger.error("[%s] Emergency close failed after SL placement failure: %s", self.symbol, _ce)
                    self.state.position_open = False
                    self._record_open_signal(
                        evt,
                        "rejected",
                        f"StopLossPlacementFailed:{sl_order.error}",
                        order_id=self._last_open_order_id,
                        client_order_id=self._last_open_client_order_id,
                    )
                    self.trader.force_flatten()
                    self.trader.confirm_flatten_complete()
                    return
                self._logger.info(
                    "[%s] STOP_MARKET SL placed: id=%s stop=%.8f qty=%.6f",
                    self.symbol,
                    sl_order.order_id,
                    float(evt.stop_loss),
                    sl_qty,
                )
                self._record_execution_event(
                    stage="order",
                    event="STOP_PLACED",
                    side=evt_side,
                    reason=f"stop={float(evt.stop_loss):.8f}",
                    client_order_id=str(getattr(sl_order, "client_order_id", "") or ""),
                    order_id=int(getattr(sl_order, "order_id", 0) or 0),
                    position_lifecycle_id=open_coid,
                )
            except Exception as e:
                self._logger.error("[%s] STOP_MARKET SL placement exception: %s", self.symbol, e)
                self._logger.error("[%s] CRITICAL: Position would be unprotected. Closing immediately.", self.symbol)
                try:
                    await self.client.close_position(self.symbol, client_order_id=self._make_client_order_id("C"))
                except Exception as _ce:
                    self._logger.error("[%s] Emergency close failed after SL placement exception: %s", self.symbol, _ce)
                self.state.position_open = False
                self._record_open_signal(
                    evt,
                    "rejected",
                    f"StopLossPlacementException:{e}",
                    order_id=self._last_open_order_id,
                    client_order_id=self._last_open_client_order_id,
                )
                self.trader.force_flatten()
                self.trader.confirm_flatten_complete()
                return

            await self._sync_dashboard_state_after_trade("open_fill")

            actual_entry = float(order.avg_price) if order.avg_price else float(evt.entry_price or 0.0)
            if self.state_writer:
                try:
                    from dashboard.state import SignalRecord
                    signal = SignalRecord(
                        timestamp=time.time(),
                        symbol=self.symbol,
                        signal_type="V5",
                        side=evt_side,
                        order_id=int(getattr(order, "order_id", 0) or 0),
                        client_order_id=str(getattr(order, "client_order_id", "") or self._last_open_client_order_id),
                        omega=evt.omega if hasattr(evt, "omega") else 0.0,
                        entry_price=actual_entry,
                        action="executed",
                        reject_reason="executed",
                        signal_tier=str(getattr(evt, "signal_tier", "") or getattr(self.trader, "signal_tier", "")),
                    )
                    self.state_writer.record_signal(signal)
                    self.state_writer.flush()
                except Exception as e:
                    self._logger.warning("[%s] record executed signal failed after fill: %s", self.symbol, e)

        except Exception as e:
            self._logger.error("[%s] Failed to open position: %s", self.symbol, e)

    async def _handle_close(self, evt: TradeEvent) -> None:
        """Handle a close event from V4LiveTrader (V5 logic)."""
        close_side = str(getattr(evt.side, "value", evt.side) or "").upper()
        entry_omega_at_close = float(self.state.entry_omega or 0.0)
        self.state.position_open = False
        self.state.unrealized_pnl = 0.0
        self.state.entry_omega = 0.0
        outcome = "tp" if evt.pnl_r > 0 else "sl"

        # Record completed trade to dashboard.
        # In live mode we prefer exchange-truth (HIST/SYNC) records to keep
        # one-close-one-trade semantics and avoid local-vs-sync double counting.
        record_live_local = str(os.environ.get("V5_RECORD_LIVE_LOCAL_TRADES", "0") or "0").strip() in {"1", "true", "yes", "on"}
        should_record_local = bool(self.dry_run or record_live_local)
        if self.state_writer and should_record_local:
            from dashboard.state import TradeRecord
            position_qty = 0.0
            _exit_reason_map = {
                "CLOSE_MAX_RR": "止盈平仓",
                "CLOSE_TRAIL": "追踪止损",
                "CLOSE_STOP": "止损平仓",
                "CLOSE_TIMEOUT": "超时平仓",
                "CLOSE_BTC_REVERSAL": "BTC反转全平",
                "CLOSE_LOGIC_KILL": "逻辑失效止损",
                "CLOSE_TIME_DECAY": "平庸单清理",
                "CLOSE_DRAWDOWN_TP": "回撤止盈",
            }
            exit_reason_cn = _exit_reason_map.get(evt.event.value, "平仓")
            # Compute PnL from available TradeEvent fields.
            # TradeEvent has pnl_r (R-multiple), close_price, entry_price, but NOT pnl_usd/quantity/opened_at.
            _entry = float(getattr(evt, "entry_price", 0.0) or 0.0) or float(self.state.entry_price or 0.0)
            _exit = float(getattr(evt, "close_price", 0.0) or 0.0) or float(self.state.last_price or 0.0)
            _qty = float(getattr(self, "_last_order_qty", 0.0) or 0.0)
            _side_val = str(getattr(evt.side, "value", evt.side) or "").upper() if evt.side else ""
            _pnl = 0.0
            if _entry > 0 and _exit > 0 and _qty > 0:
                if _side_val in ("BUY", "LONG"):
                    _pnl = (_exit - _entry) * _qty
                elif _side_val in ("SELL", "SHORT"):
                    _pnl = (_entry - _exit) * _qty
            _open_coid = str(getattr(self, "_last_open_client_order_id", "") or "").strip()
            _close_coid = str(getattr(self, "_last_close_client_order_id", "") or "").strip()
            if (not _open_coid) and _close_coid:
                _open_coid = _close_coid
            missing: list[str] = []
            if not _open_coid:
                missing.append("position_lifecycle_id")
            if not _open_coid:
                missing.append("open_client_order_id")
            if float(getattr(self, "_last_open_fill_ts", 0.0) or 0.0) <= 0 or float(getattr(self, "_last_open_fill_price", 0.0) or 0.0) <= 0 or float(getattr(self, "_last_open_fill_qty", 0.0) or 0.0) <= 0:
                missing.append("open_fill")
            if not _close_coid:
                missing.append("close_client_order_id")
            trade = TradeRecord(
                signal_id=_open_coid or f"local_{self.symbol}_{int(time.time() * 1000)}",
                position_lifecycle_id=_open_coid,
                client_order_id=_close_coid,
                open_client_order_id=_open_coid,
                close_client_order_id=_close_coid,
                open_fill_ts=float(getattr(self, "_last_open_fill_ts", 0.0) or 0.0),
                open_fill_price=float(getattr(self, "_last_open_fill_price", 0.0) or 0.0),
                open_fill_qty=float(getattr(self, "_last_open_fill_qty", 0.0) or 0.0) or float(_qty or 0.0),
                close_fill_ts=time.time(),
                close_fill_price=_exit,
                close_fill_qty=float(_qty or 0.0),
                symbol=self.symbol,
                side=_side_val,
                entry_price=_entry,
                exit_price=_exit,
                quantity=_qty,
                pnl_usd=_pnl,
                pnl_r=float(getattr(evt, "pnl_r", 0.0) or 0.0),
                outcome=outcome,
                opened_at=float(getattr(self, "_last_open_ts", 0.0) or 0.0) or time.time() - 3600,
                closed_at=time.time(),
                omega_at_entry=float(getattr(evt, "omega", 0.0) or entry_omega_at_close or 0.0),
                signal_type="V5",
                exit_reason_cn=exit_reason_cn,
                invalid_for_parity=bool(missing),
                invalid_reason=_compose_parity_invalid_reason("live_local_fallback", missing),
            )
            self.state_writer.record_trade(trade)
            self.state_writer.flush()
        elif self.state_writer and (not self.dry_run):
            self._logger.debug("[%s] Skip local V5 trade record in live mode; waiting exchange sync/backfill", self.symbol)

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
                await self._cancel_orders(context="CLOSE", scope="protective_only")
            except Exception:
                pass

            # Close position
            close_coid = self._make_client_order_id("C")
            result = await self.client.close_position(self.symbol, client_order_id=close_coid)
            if result and result.error:
                self._logger.error("[%s] Close failed: %s", self.symbol, result.error)
            else:
                self._logger.info("[%s] Position closed successfully", self.symbol)
                if (not STRATEGY_PARITY_MODE) and LIVE_ENABLE_GRM and (not PURE_EXECUTOR_MODE):
                    try:
                        get_global_risk_manager().remove_position(str(self.symbol).upper())
                    except Exception:
                        pass
                self._last_close_order_id = int(getattr(result, "order_id", 0) or 0) if result else 0
                self._last_close_client_order_id = str(getattr(result, "client_order_id", "") or close_coid)
                src0 = str(getattr(evt, "instruction_source", "") or "").strip()
                audit_id = str(getattr(evt, "audit_id", "") or "").strip()
                audit_reason = str(getattr(evt, "audit_reason", "") or "").strip()
                close_reason = str(evt.event.value)
                if src0:
                    close_reason = f"{close_reason}|src={src0}"
                if audit_id:
                    close_reason = f"{close_reason}|audit_id={audit_id}"
                if audit_reason:
                    close_reason = f"{close_reason}|audit_reason={audit_reason}"
                self._record_execution_event(
                    stage="close",
                    event="POSITION_CLOSED",
                    reason=close_reason,
                    side=close_side,
                    client_order_id=self._last_close_client_order_id,
                    order_id=self._last_close_order_id,
                    position_lifecycle_id=str(getattr(self, "_last_open_client_order_id", "") or "").strip(),
                )
                if audit_id and str(src0).strip().lower() in {"hermes_stoploss", "hermes_takeprofit"}:
                    self._record_execution_event(
                        stage="hermes",
                        event="STOP_EXIT" if str(src0).strip().lower() == "hermes_stoploss" else "TP_EXIT",
                        reason=f"audit_id={audit_id}|reason={close_reason}",
                        side=close_side,
                        client_order_id=self._last_close_client_order_id,
                        order_id=self._last_close_order_id,
                        position_lifecycle_id=str(getattr(self, "_last_open_client_order_id", "") or "").strip(),
                    )
                try:
                    cancel_all_after_close = str(os.environ.get("V5_CANCEL_ALL_ORDERS_AFTER_CLOSE", "1") or "1").strip().lower() in {"1", "true", "yes", "y", "on"}
                    if cancel_all_after_close:
                        await self._cancel_orders(context="POST_CLOSE_CANCEL_ALL", scope="all")
                        try:
                            await asyncio.sleep(0.2)
                            await self._cancel_orders(context="POST_CLOSE_CANCEL_ALL_2", scope="all")
                        except Exception:
                            pass
                        self._record_execution_event(
                            stage="order",
                            event="CANCEL_ALL_AFTER_CLOSE",
                            reason="ok",
                            side=close_side,
                        )
                except Exception as e:
                    self._logger.warning("[%s] cancel all orders after close failed: %s", self.symbol, e)
                    try:
                        self._record_execution_event(
                            stage="order",
                            event="CANCEL_ALL_AFTER_CLOSE_FAILED",
                            reason=str(e),
                            side=close_side,
                        )
                    except Exception:
                        pass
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
                            reason_cn = _exit_reason_map.get(evt.event.value, "平仓")
                            for t in reversed(self.state_writer._state.trades):
                                if t.symbol != self.symbol:
                                    continue
                                if float(t.closed_at or 0.0) < now_ts - 120:
                                    break
                                if not str(getattr(t, "exit_reason_cn", "") or "").strip() or str(getattr(t, "exit_reason_cn", "") or "") == "历史补账":
                                    t.exit_reason_cn = reason_cn
                                if getattr(t, "open_client_order_id", "") in (None, ""):
                                    if str(getattr(self, "_last_open_client_order_id", "") or "").strip():
                                        t.open_client_order_id = str(getattr(self, "_last_open_client_order_id", "") or "")
                                if getattr(t, "open_client_order_id", "") in (None, ""):
                                    if str(getattr(t, "close_client_order_id", "") or "").strip():
                                        t.open_client_order_id = str(getattr(t, "close_client_order_id", "") or "")
                                if getattr(t, "close_client_order_id", "") in (None, ""):
                                    if str(getattr(self, "_last_close_client_order_id", "") or "").strip():
                                        t.close_client_order_id = str(getattr(self, "_last_close_client_order_id", "") or "")
                                if float(getattr(t, "open_fill_ts", 0.0) or 0.0) <= 0:
                                    if float(getattr(self, "_last_open_fill_ts", 0.0) or 0.0) > 0:
                                        t.open_fill_ts = float(getattr(self, "_last_open_fill_ts", 0.0) or 0.0)
                                        t.open_fill_price = float(getattr(self, "_last_open_fill_price", 0.0) or 0.0)
                                        t.open_fill_qty = float(getattr(self, "_last_open_fill_qty", 0.0) or 0.0)
                                if float(getattr(t, "close_fill_ts", 0.0) or 0.0) <= 0:
                                    if float(getattr(t, "closed_at", 0.0) or 0.0) > 0:
                                        t.close_fill_ts = float(getattr(t, "closed_at", 0.0) or 0.0)
                                        t.close_fill_price = float(getattr(t, "exit_price", 0.0) or 0.0)
                                        t.close_fill_qty = abs(float(getattr(t, "quantity", 0.0) or 0.0))
                                if getattr(t, "position_lifecycle_id", "") in (None, ""):
                                    if str(getattr(t, "open_client_order_id", "") or "").strip():
                                        t.position_lifecycle_id = str(getattr(t, "open_client_order_id", "") or "")
                                if getattr(t, "signal_id", "") in (None, ""):
                                    _sig_seed = str(getattr(t, "position_lifecycle_id", "") or getattr(t, "open_client_order_id", "") or getattr(t, "close_client_order_id", "") or "")
                                    if _sig_seed:
                                        t.signal_id = _sig_seed
                                missing: list[str] = []
                                if not str(getattr(t, "signal_id", "") or "").strip():
                                    missing.append("signal_id")
                                if not str(getattr(t, "position_lifecycle_id", "") or "").strip():
                                    missing.append("position_lifecycle_id")
                                if not str(getattr(t, "open_client_order_id", "") or "").strip():
                                    missing.append("open_client_order_id")
                                if not str(getattr(t, "close_client_order_id", "") or "").strip():
                                    missing.append("close_client_order_id")
                                if float(getattr(t, "open_fill_ts", 0.0) or 0.0) <= 0 or float(getattr(t, "open_fill_price", 0.0) or 0.0) <= 0 or float(getattr(t, "open_fill_qty", 0.0) or 0.0) <= 0:
                                    missing.append("open_fill")
                                if float(getattr(t, "close_fill_ts", 0.0) or 0.0) <= 0 or float(getattr(t, "close_fill_price", 0.0) or 0.0) <= 0 or float(getattr(t, "close_fill_qty", 0.0) or 0.0) <= 0:
                                    missing.append("close_fill")
                                t.invalid_for_parity = bool(missing)
                                existing_reason = str(getattr(t, "invalid_reason", "") or "").strip()
                                reason_prefix = existing_reason or str(getattr(t, "signal_type", "") or "").strip().lower()
                                t.invalid_reason = _compose_parity_invalid_reason(reason_prefix, missing)
                            self.state_writer.flush()
                            self._logger.info("[%s] Trade sync after close: %d trades added", self.symbol, added)
                    except Exception as e:
                        self._logger.warning("[%s] Trade sync after close failed: %s", self.symbol, e)
                await self._cleanup_residual_protective_orders(context=evt.event.value, expect_position_open=False)

                await self._sync_dashboard_state_after_trade("close_fill")
        except Exception as e:
            self._logger.error("[%s] Failed to close position: %s", self.symbol, e)

    async def _handle_harvest_reduce(self, evt: TradeEvent) -> None:
        """Handle CLOSE_MAX_RR: reduce 80% of position, keep 20% with locked stop."""
        HARVEST_RATIO = float(getattr(evt, "close_ratio", 0.80) or 0.80)
        HARVEST_RATIO = max(0.0, min(1.0, HARVEST_RATIO))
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
                await self._cancel_orders(context="HARVEST_MAX_RR", scope="protective_only")
            except Exception:
                pass

            order = await self.client.reduce_position(
                self.symbol,
                reduce_ratio=HARVEST_RATIO,
                client_order_id=self._make_client_order_id("R"),
            )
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
                                t.exit_reason_cn = f"MAX_RR减仓{HARVEST_RATIO * 100:.0f}%"
                            if getattr(t, "open_client_order_id", "") in (None, ""):
                                if str(getattr(self, "_last_open_client_order_id", "") or "").strip():
                                    t.open_client_order_id = str(getattr(self, "_last_open_client_order_id", "") or "")
                        self.state_writer.flush()
                except Exception as e:
                    self._logger.warning("[%s] Harvest trade sync failed: %s", self.symbol, e)

            # Update stop-loss for remaining position
            pos = await self.client.get_position(self.symbol)
            amt = float(pos.get("positionAmt", 0.0) or 0.0) if pos else 0.0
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
                            self._logger.info("[%s] Harvest: remaining position SL set at %.4f", self.symbol, stop_price)
                        if self.leverage > 0 and self.state.entry_price > 0:
                            pos_side = "LONG" if amt > 0 else "SHORT"
                            zl_sl, _, margin_loss_cap = self._calc_dynamic_zero_liq_stop(self.state.entry_price, pos_side, self.leverage)
                            self._logger.info(
                                "[%s] Harvest: ZERO_LIQUIDATION local-only stop=%.4f (lev=%dx cap=%.2f%%)",
                                self.symbol,
                                zl_sl,
                                self.leverage,
                                margin_loss_cap * 100.0,
                            )
                    except Exception as e:
                        self._logger.warning("[%s] Harvest SL placement failed: %s", self.symbol, e)
                self.state.position_open = True
            else:
                self.state.position_open = False

            await self._cleanup_residual_protective_orders(context="HARVEST_MAX_RR", expect_position_open=abs(amt) > 1e-12)

            self._logger.info("[%s] Harvest complete: reduced %.0f%%, remaining qty=%.6f", self.symbol, HARVEST_RATIO * 100.0, abs(amt))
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
                await self._cancel_orders(context="REDUCE", scope="protective_only")
            except Exception:
                pass

            order = await self.client.reduce_position(
                self.symbol,
                reduce_ratio=ratio,
                client_order_id=self._make_client_order_id("R"),
            )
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
                                if evt.event == EventType.REDUCE_PRINCIPAL_OUT:
                                    t.exit_reason_cn = "出本金减仓"
                                else:
                                    t.exit_reason_cn = "BTC反转减仓"
                            if getattr(t, "open_client_order_id", "") in (None, ""):
                                if str(getattr(self, "_last_open_client_order_id", "") or "").strip():
                                    t.open_client_order_id = str(getattr(self, "_last_open_client_order_id", "") or "")
                        self.state_writer.flush()
                except Exception as e:
                    self._logger.warning("[%s] Reduce trade sync failed: %s", self.symbol, e)

            pos = await self.client.get_position(self.symbol)
            amt = float(pos.get("positionAmt", 0.0) or 0.0) if pos else 0.0
            self.state.position_open = abs(amt) > 1e-12
            if pos and self.state.position_open:
                self.state.entry_price = float(pos.get("entryPrice", self.state.entry_price) or self.state.entry_price)
                self.state.unrealized_pnl = float(pos.get("unRealizedProfit", 0) or 0.0)
                try:
                    evt_side = _evt_side_value(evt)
                    sl_side = "SELL" if evt_side == "LONG" else "BUY"
                    position_side = evt_side if evt_side else str(pos.get("positionSide", "BOTH") or "BOTH")
                    sl_qty = abs(amt)
                    if sl_qty > 0 and float(getattr(evt, "stop_loss", 0.0) or 0.0) > 0:
                        sl_coid = ""
                        try:
                            sl_coid = self._make_client_order_id("S")
                        except Exception:
                            sl_coid = ""
                        sl_order = await self.client.place_stop_market_order(
                            symbol=self.symbol,
                            side=sl_side,
                            quantity=sl_qty,
                            stop_price=float(getattr(evt, "stop_loss", 0.0) or 0.0),
                            position_side=position_side,
                            client_order_id=sl_coid,
                        )
                        if sl_order.error:
                            self._logger.warning("[%s] Reduce SL placement failed: %s", self.symbol, sl_order.error)
                            self._logger.error("[%s] CRITICAL: Remaining position would be unprotected after reduce. Closing immediately.", self.symbol)
                            try:
                                close_coid = ""
                                try:
                                    close_coid = self._make_client_order_id("C")
                                except Exception:
                                    close_coid = ""
                                await self.client.close_position(self.symbol, client_order_id=close_coid)
                            except Exception as _ce:
                                self._logger.error("[%s] Emergency close failed after reduce SL placement failure: %s", self.symbol, _ce)
                except Exception as e:
                    self._logger.warning("[%s] Reduce SL placement failed: %s", self.symbol, e)
                    self._logger.error("[%s] CRITICAL: Remaining position may be unprotected after reduce exception. Closing immediately.", self.symbol)
                    try:
                        close_coid = ""
                        try:
                            close_coid = self._make_client_order_id("C")
                        except Exception:
                            close_coid = ""
                        await self.client.close_position(self.symbol, client_order_id=close_coid)
                    except Exception as _ce:
                        self._logger.error("[%s] Emergency close failed after reduce SL placement exception: %s", self.symbol, _ce)

            await self._cleanup_residual_protective_orders(context=evt.event.value, expect_position_open=self.state.position_open)
        except Exception as e:
            self._logger.error("[%s] Failed to reduce position: %s", self.symbol, e)

    def get_status(self) -> dict[str, Any]:
        """Get agent status for monitoring."""
        trader_state = dict(self.trader.get_state() or {})
        try:
            trader_state["ws_diag"] = {
                "interval_ms": int(self._kline_interval_ms),
                "last_closed_ms": int(self._last_closed_kline_start_ms or 0),
                "last_close_time_ms": int(self._ws_last_closed_close_time_ms or 0),
                "dup": int(self._ws_dup_count),
                "late": int(self._ws_late_count),
                "gap": int(self._ws_gap_count),
                "gap_bars_total": int(self._ws_gap_bars_total),
                "last_gap_bars": int(self._ws_last_gap_bars),
                "last_gap_from_ms": int(self._ws_last_gap_from_ms),
                "last_gap_to_ms": int(self._ws_last_gap_to_ms),
                "last_anomaly_ts": float(self._ws_last_anomaly_ts or 0.0),
                "recent_closed": list(self._ws_recent_closed)[-5:],
                "cfg_path": str(self._cfg_path or ""),
                "cfg_sha1": str(self._cfg_sha1 or ""),
            }
        except Exception:
            pass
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


def _load_strategy_paths(state_dir: Path) -> dict[str, str]:
    p = state_dir / "strategy_paths.json"
    if not p.exists():
        return {}
    try:
        raw = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(raw, dict) and isinstance(raw.get("paths"), dict):
            raw = raw.get("paths") or {}
        if not isinstance(raw, dict):
            return {}
        out: dict[str, str] = {}
        for k, v in raw.items():
            if not k or not v:
                continue
            out[str(k).upper().strip()] = str(v).strip()
        return out
    except Exception:
        return {}


def build_v5_trader(coin: str, *, symbol: str = "", strategy_paths: dict[str, str] | None = None) -> V4LiveTrader:
    """Build a V4LiveTrader (V5 logic) from config for a specific coin."""
    config_dir = ROOT / "config" / "strategies"
    config_path: Path = config_dir / f"{coin.lower()}02_golden.json"
    sp = strategy_paths or {}
    if symbol:
        k = str(symbol).upper().strip()
        if k in sp:
            p = Path(str(sp[k]))
            if not p.is_absolute():
                p = ROOT / p
            config_path = p
    if coin:
        k = str(coin).upper().strip()
        if k in sp:
            p = Path(str(sp[k]))
            if not p.is_absolute():
                p = ROOT / p
            config_path = p

    if not config_path.exists():
        raise FileNotFoundError(f"V5 config not found: {config_path}")

    raw = config_path.read_bytes()
    trader = V4LiveTrader.from_config(str(config_path), coin=coin)
    try:
        setattr(trader, "_config_path", str(config_path))
        setattr(trader, "_config_sha1", hashlib.sha1(raw).hexdigest())
    except Exception:
        pass
    return trader


def _load_strategy_pack_for_live() -> StrategyPack | None:
    pack_path = str(os.environ.get("V5_STRATEGY_PACK_PATH", "") or "").strip()
    if not pack_path:
        return None
    try:
        return read_strategy_pack(pack_path)
    except Exception as e:
        logger.warning("[StrategyPack] Failed to read %s: %s", pack_path, e)
        return None


async def _apply_event_state(
    event_state: EventState,
    agents: dict[str, V5TradingAgent],
    state_writer: StateWriter,
    client: BinanceClient | None,
    dry_run: bool,
) -> EventState:
    current = event_state
    actionable = (not STRATEGY_PARITY_MODE) and current.mode in EVENT_ACTIONABLE_MODES
    should_execute_now = (not STRATEGY_PARITY_MODE) and current.requested_by == "dashboard" and current.status == "requested"

    for agent in agents.values():
        agent.event_mode = current.mode

    if client is None or not actionable:
        current.last_applied_at = time.time()
        current.status = "applied"
        if not current.message:
            current.message = "mode_applied"
        if STRATEGY_PARITY_MODE and current.mode in EVENT_ACTIONABLE_MODES:
            current.message = f"observe_only:{current.mode}"
        state_writer._state.event_state = current
        return current

    actions: list[str] = []
    target_syms: set[str] = set()
    try:
        if isinstance(current.candidate_symbols, list) and current.candidate_symbols:
            target_syms = {str(s).upper().strip() for s in current.candidate_symbols if s}
    except Exception:
        target_syms = set()
    for sym, agent in agents.items():
        try:
            if target_syms and str(sym).upper().strip() not in target_syms:
                continue
            status = agent.get_status()
            if not status.get("position_open"):
                continue
            position_side = str(status.get("position_side", "NONE") or "NONE").upper()
            if position_side == "BUY":
                position_side = "LONG"
            elif position_side == "SELL":
                position_side = "SHORT"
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
                    agent.trader.confirm_flatten_complete()
                except Exception:
                    pass
                agent.state.position_open = False
                continue
            await agent._cancel_orders(context=f"EVENT_CLOSE:{current.mode}", scope="all")
            close_coid = ""
            try:
                close_coid = agent._make_client_order_id("C")
            except Exception:
                close_coid = ""
            result = await client.close_position(sym, client_order_id=close_coid)
            if result and result.error:
                logger.error("[%s] Event close failed under %s: %s", sym, current.mode, result.error)
                actions.append(f"{sym}:close_failed")
            else:
                logger.warning("[%s] Event close executed under %s", sym, current.mode)
                try:
                    setattr(agent, "_last_close_order_id", int(getattr(result, "order_id", 0) or 0) if result else 0)
                    setattr(agent, "_last_close_client_order_id", str(getattr(result, "client_order_id", "") or close_coid))
                except Exception:
                    pass
                try:
                    await asyncio.sleep(1.5)
                    lookback_s = float(os.environ.get("TRADE_SYNC_LOOKBACK_SEC", "3600") or 3600)
                    now_ts = time.time()
                    start_ts = max(float(state_writer._state.system_start_time or 0.0), now_ts - lookback_s)
                    added = await _backfill_trade_history_from_exchange(state_writer, client, [sym], start_ts)
                    if added > 0:
                        for t in reversed(state_writer._state.trades):
                            if t.symbol != sym:
                                continue
                            if float(t.closed_at or 0.0) < now_ts - 120:
                                break
                            if not str(getattr(t, "exit_reason_cn", "") or "").strip() or str(getattr(t, "exit_reason_cn", "") or "") == "历史补账":
                                t.exit_reason_cn = f"事件平仓:{current.mode}"
                            if getattr(t, "open_client_order_id", "") in (None, ""):
                                if str(getattr(agent, "_last_open_client_order_id", "") or "").strip():
                                    t.open_client_order_id = str(getattr(agent, "_last_open_client_order_id", "") or "")
                        state_writer.flush()
                except Exception as e:
                    logger.warning("[%s] Event close backfill failed under %s: %s", sym, current.mode, e)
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
                    agent.trader.confirm_flatten_complete()
                except Exception:
                    pass
                agent.state.position_open = False
        except Exception as e:
            logger.error("[%s] Event action failed under %s: %s", sym, current.mode, e)

    if (not DISABLE_NEW_OPENS) and should_execute_now and current.mode in {"FORCE_LONG", "FORCE_SHORT"} and current.ready_to_execute:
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
                open_coid = ""
                try:
                    open_coid = agent._make_client_order_id("O")
                except Exception:
                    open_coid = ""
                order = await client.place_market_order(
                    sym,
                    open_side,
                    quantity,
                    position_side=position_side,
                    client_order_id=open_coid,
                )
                if order.error:
                    logger.error("[%s] Event entry failed under %s: %s", sym, current.mode, order.error)
                    continue
                try:
                    if open_coid:
                        setattr(agent, "_last_open_client_order_id", open_coid)
                except Exception:
                    pass
                executed_qty = float(order.executed_qty) if order.executed_qty > 0 else float(quantity)
                entry_price = float(order.avg_price) if order.avg_price and order.avg_price > 0 else last_price
                stop_price = entry_price * (1.0 - EVENT_STOP_BUFFER_PCT) if position_side == "LONG" else entry_price * (1.0 + EVENT_STOP_BUFFER_PCT)
                sl_side = "SELL" if position_side == "LONG" else "BUY"
                sl_coid = ""
                try:
                    sl_coid = agent._make_client_order_id("S")
                except Exception:
                    sl_coid = ""
                sl_order = await client.place_stop_market_order(
                    symbol=sym,
                    side=sl_side,
                    quantity=executed_qty,
                    stop_price=stop_price,
                    position_side=position_side,
                    client_order_id=sl_coid,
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
    current.status = "applied"
    current.message = ", ".join(actions) if actions else "no matching positions"
    state_writer._state.event_state = current
    return current


async def run_v5_trading_system(
    symbols: list[str],
    api_key: str,
    api_secret: str,
    dry_run: bool = True,
    testnet: bool = False,
    leverage: int = DEFAULT_LEVERAGE,
    max_notional_usd: float = 0.0,
    risk_usd: float = 20.0,
    no_backfill: bool = False,
) -> None:
    """Main V5 trading loop."""
    strategy_pack = _load_strategy_pack_for_live()
    global LIVE_ENABLE_GRM, LIVE_GRM_NOTIONAL_CAP_USD, LIVE_GRM_LEVERAGE_CAP
    if strategy_pack is not None:
        try:
            LIVE_ENABLE_GRM = bool(getattr(strategy_pack, "enable_grm", False))
        except Exception:
            LIVE_ENABLE_GRM = False
        try:
            if not LIVE_ENABLE_GRM:
                leverage = int(getattr(strategy_pack, "default_leverage", leverage) or leverage)
            else:
                LIVE_GRM_LEVERAGE_CAP = int(getattr(strategy_pack, "default_leverage", 0) or 0)
        except Exception:
            pass
        try:
            if LIVE_ENABLE_GRM:
                LIVE_GRM_NOTIONAL_CAP_USD = 0.0
                os.environ["MAX_NOTIONAL_USD_PER_TRADE"] = "0"
            else:
                env_notional_raw = os.environ.get("MAX_NOTIONAL_USD_PER_TRADE")
                env_notional = 0.0
                try:
                    if env_notional_raw is not None and str(env_notional_raw).strip() != "":
                        env_notional = float(env_notional_raw)
                except Exception:
                    env_notional = 0.0
                if float(max_notional_usd or 0.0) > 0:
                    os.environ["MAX_NOTIONAL_USD_PER_TRADE"] = str(float(max_notional_usd))
                elif env_notional > 0:
                    max_notional_usd = float(env_notional)
                    os.environ["MAX_NOTIONAL_USD_PER_TRADE"] = str(float(env_notional))
                else:
                    max_notional_usd = 0.0
                    os.environ["MAX_NOTIONAL_USD_PER_TRADE"] = "0"
        except Exception:
            pass
        try:
            s_thr = float(getattr(strategy_pack, "signal_tier_s_omega", 0.0) or 0.0)
            a_thr = float(getattr(strategy_pack, "signal_tier_a_omega", 0.0) or 0.0)
            if s_thr > 0:
                os.environ["SIGNAL_TIER_S_OMEGA"] = str(s_thr)
            if a_thr > 0:
                os.environ["SIGNAL_TIER_A_OMEGA"] = str(a_thr)
        except Exception:
            pass
        try:
            allow_tiers = str(getattr(strategy_pack, "allow_tiers", "") or "").strip().upper()
            if allow_tiers:
                os.environ["OPEN_ALLOW_TIERS"] = allow_tiers
        except Exception:
            pass
        if LIVE_ENABLE_GRM:
            try:
                env_slots_raw = os.environ.get("V5_GRM_TOTAL_SLOTS")
                env_slots = 0
                try:
                    if env_slots_raw is not None and str(env_slots_raw).strip() != "":
                        env_slots = int(float(env_slots_raw))
                except Exception:
                    env_slots = 0
                syms0 = [str(s).upper().strip() for s in (symbols or []) if str(s).strip()]
                syms0 = [s for s in syms0 if s != "BTCUSDT"]
                slots = int(env_slots) if int(env_slots or 0) > 0 else int(len(syms0) or 24)
                os.environ["V5_GRM_TOTAL_SLOTS"] = str(int(slots))
                grm = init_global_risk_manager(total_slots=slots)
            except Exception:
                grm = get_global_risk_manager()
            try:
                w0 = float(getattr(strategy_pack, "wallet_balance_usd", 0.0) or 0.0)
                if w0 > 0:
                    grm.update_wallet_balance(w0)
            except Exception:
                pass
    logger.info("=" * 60)
    logger.info("V5 TRADING SYSTEM - FULL V5LIVETRADER INTEGRATION")
    logger.info("=" * 60)
    logger.info("Symbols: %s", ", ".join(symbols))
    # Log whitelist/blacklist configuration
    if _ACTIVE_SYMBOLS:
        logger.info("Symbol filter: WHITELIST mode (V5_ACTIVE_SYMBOLS)")
    elif _DISABLED_SYMBOLS:
        logger.info("Symbol filter: BLACKLIST mode (V5_DISABLED_SYMBOLS)")
    logger.info("Mode: %s", "DRY RUN" if dry_run else "LIVE TRADING")
    logger.info("Testnet: %s", testnet)
    if LIVE_ENABLE_GRM:
        logger.info("Leverage: DYNAMIC (GRM tier-based)")
    else:
        logger.info("Leverage: %dx", leverage)
    if strategy_pack is not None:
        logger.info("StrategyPack: %s", getattr(strategy_pack, "pack_id", ""))
        logger.info(
            "StrategyPack tiers: S>=%.4f A>=%.4f",
            float(getattr(strategy_pack, "signal_tier_s_omega", 0.0) or 0.0),
            float(getattr(strategy_pack, "signal_tier_a_omega", 0.0) or 0.0),
        )
    if LIVE_ENABLE_GRM:
        if float(LIVE_GRM_NOTIONAL_CAP_USD or 0.0) > 0:
            logger.info("Notional per trade: DYNAMIC (GRM), hard_cap=$%.2f", float(LIVE_GRM_NOTIONAL_CAP_USD))
        else:
            logger.info("Notional per trade: DYNAMIC (GRM), hard_cap=DISABLED")
    else:
        if float(max_notional_usd or 0.0) > 0:
            logger.info("Max notional per trade: $%.2f", max_notional_usd)
        else:
            logger.info("Max notional per trade: DISABLED")
    logger.info("Risk per trade: $%.2f", risk_usd)
    logger.info("Signal tiers: S>=%.4f A>=%.4f",
        float(os.environ.get("SIGNAL_TIER_S_OMEGA", 0.0) or 0.0),
        float(os.environ.get("SIGNAL_TIER_A_OMEGA", 0.0) or 0.0),
    )
    logger.info("=" * 60)

    # Initialize Binance client
    client = BinanceClient(
        api_key=api_key,
        api_secret=api_secret,
        testnet=testnet,
    )

    # Initialize dashboard state writer
    state_writer = StateWriter()
    logger.info("[State] Using state directory: %s", getattr(state_writer, "_dir", "<unknown>"))

    # Build agents (one per symbol)
    agents: dict[str, V5TradingAgent] = {}
    last_exchange_backfill_ts = 0.0
    exchange_backfill_cooldown_s = 600.0
    orphan_only_symbols: set[str] = set()

    async with client:
        try:
            auto_adopt = str(os.environ.get("V5_AUTO_ADOPT_EXCHANGE_POSITIONS", "1") or "1").strip().lower() not in {"0", "false", "no", "off"}
            if auto_adopt and (not dry_run) and bool(api_key and api_secret):
                poss = await client.get_positions()
                extra: list[str] = []
                for p in (poss or []):
                    try:
                        amt = float(p.get("positionAmt", 0) or 0.0)
                    except Exception:
                        amt = 0.0
                    if abs(amt) <= 1e-12:
                        continue
                    sym = str(p.get("symbol") or "").upper().strip()
                    if sym:
                        extra.append(sym)
                if extra:
                    base = [str(s).upper().strip() for s in (symbols or []) if str(s).strip()]
                    merged: list[str] = []
                    seen: set[str] = set()
                    for s in base + extra:
                        if not s:
                            continue
                        if s in seen:
                            continue
                        seen.add(s)
                        merged.append(s)
                    add_syms = [s for s in merged if s not in set(base)]
                    if add_syms:
                        logger.warning("Auto-adopted exchange open positions into symbols: %s", ", ".join(add_syms))
                    symbols = merged
        except Exception as e:
            logger.warning("Auto-adopt exchange positions failed: %s", e)

        try:
            if LIVE_ENABLE_GRM:
                syms0 = [str(s).upper().strip() for s in (symbols or []) if str(s).strip()]
                syms0 = [s for s in syms0 if s != "BTCUSDT"]
                slots = int(len(syms0) or 24)
                os.environ["V5_GRM_TOTAL_SLOTS"] = str(int(slots))
                try:
                    get_global_risk_manager().set_total_slots(int(slots))
                except Exception:
                    pass
        except Exception:
            pass

        state_dir = Path(getattr(state_writer, "_dir", ROOT / "state_live"))
        run_env: dict[str, Any] = {}
        pack_id = str(getattr(strategy_pack, "pack_id", "") or "") if strategy_pack is not None else ""
        git_sha = str(getattr(strategy_pack, "git_sha", "") or "") if strategy_pack is not None else ""
        if (not pack_id) and (not git_sha):
            try:
                sp_raw = json.loads((state_dir / "strategy_pack.json").read_text(encoding="utf-8"))
                pack_id = str(sp_raw.get("pack_id") or "")
                git_sha = str(sp_raw.get("git_sha") or "")
            except Exception:
                pass
        try:
            run_env = {
                "generated_at": time.time(),
                "timestamp": time.time(),
                "dry_run": bool(dry_run),
                "exchange": "binance",
                "testnet": bool(testnet),
                "margin_mode": "isolated",
                "fee_rate": 0.0,
                "slippage": 0.0,
                "catalog_id": pack_id,
                "param_hash": "",
                "last_opt": 0.0,
                "runtime_version": git_sha,
                "leverage": int(leverage),
                "max_notional_usd": float(max_notional_usd or 0.0),
                "risk_usd": float(risk_usd or 0.0),
                "symbols": [str(s).upper().strip() for s in symbols],
            }
            keys = [
                "DISABLE_NEW_OPENS",
                "DISABLE_NEW_OPENS_SYMBOLS",
                "OPEN_ALLOW_TIERS",
                "MAX_NOTIONAL_USD_PER_TRADE",
                "MAX_MARGIN_USD_PER_TRADE",
                "BINANCE_TRUST_ENV",
                "V5_LIVE_FEED_RECORD_DIR",
                "V5_LIVE_INPUT_RECORDING",
                "MAX_PROTECTIVE_ORDERS_PER_SYMBOL",
                "V5_GRM_TOTAL_SLOTS",
                "V5_HERMES_STOPLOSS_ENABLE",
                "V5_HERMES_STOPLOSS_USE_LLM",
                "V5_HERMES_STOPLOSS_MODEL",
                "V5_HERMES_STOPLOSS_TIMEOUT_SEC",
                "V5_HERMES_TAKEPROFIT_ENABLE",
                "V5_HERMES_TAKEPROFIT_USE_LLM",
                "V5_HERMES_TAKEPROFIT_MODEL",
                "V5_HERMES_TAKEPROFIT_TIMEOUT_SEC",
                "V5_HERMES_TP_MIN_BEST_ROI_PCT",
                "V5_HERMES_TP_DD_STEP_PCT",
                "V5_HERMES_TP_FORCE_EXIT_DD_PCT",
            ]
            for k in keys:
                v = os.environ.get(k)
                if v is not None:
                    run_env[k] = str(v)
            (state_dir / "run_env.json").write_text(
                json.dumps(run_env, ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            try:
                stamp = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
                arc_dir = state_dir / "run_env_archive"
                arc_dir.mkdir(parents=True, exist_ok=True)
                (arc_dir / f"run_env_{stamp}.json").write_text(
                    json.dumps(run_env, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )
            except Exception:
                pass
        except Exception as e:
            logger.warning("[State] Failed to write run_env.json: %s", e)

        skip_exchange_setup = str(os.environ.get("V5_SKIP_EXCHANGE_SETUP", "0") or "0").strip().lower() in {"1", "true", "yes", "y", "on"}

        # Initialize each agent (pre-exchange-setup) to ensure dashboard state updates fast even if exchange calls are slow.
        strategy_paths = _load_strategy_paths(state_dir)
        temp_agents = {}
        for sym in symbols:
            base_coin = sym.replace("USDT", "")
            trader = build_v5_trader(base_coin, symbol=sym, strategy_paths=strategy_paths)
            agent = V5TradingAgent(
                symbol=sym,
                trader=trader,
                binance_client=client,
                dry_run=dry_run,
                leverage=leverage,
                max_notional_usd=max_notional_usd,
                risk_usd=risk_usd,
                state_writer=state_writer,
                orphan_only=(str(sym).upper().strip() in orphan_only_symbols),
            )
            temp_agents[sym] = agent
            logger.info("[%s] V5 agent created", sym)
        agents = temp_agents

        try:
            fee_rate = 0.0
            slippage = 0.0
            last_opt = 0.0
            cfg_hashes: dict[str, str] = {}
            for sym, agent in agents.items():
                sha = str(getattr(agent.trader, "_config_sha1", "") or "")
                cfg_hashes[str(sym).upper().strip()] = sha
                p = str(getattr(agent.trader, "_config_path", "") or "").strip()
                if p:
                    try:
                        st = Path(p).stat()
                        last_opt = max(float(last_opt), float(st.st_mtime))
                    except Exception:
                        pass
                    if fee_rate <= 0.0 and slippage <= 0.0:
                        try:
                            cfg_raw = json.loads(Path(p).read_text(encoding="utf-8"))
                            cost = cfg_raw.get("cost_model") or {}
                            fee_rate = float(cost.get("fee_per_side") or 0.0)
                            slippage = float(cost.get("slippage_per_side") or 0.0)
                        except Exception:
                            pass

            param_payload = {
                "catalog_id": pack_id,
                "runtime_version": git_sha,
                "symbols": sorted([str(s).upper().strip() for s in symbols]),
                "strategy_paths": {str(k).upper().strip(): str(v) for k, v in (strategy_paths or {}).items()},
                "configs": {k: v for k, v in sorted(cfg_hashes.items())},
            }
            param_hash = hashlib.sha1(json.dumps(param_payload, ensure_ascii=False, sort_keys=True).encode("utf-8")).hexdigest()[:16]

            state_writer._state.exchange = "binance"
            state_writer._state.fee_rate = float(fee_rate or 0.0)
            state_writer._state.slippage = float(slippage or 0.0)
            state_writer._state.margin_mode = "isolated"
            state_writer._state.catalog_id = pack_id
            state_writer._state.param_hash = str(param_hash)
            state_writer._state.last_opt = float(last_opt or 0.0)
            state_writer._state.runtime_version = git_sha

            try:
                run_env["fee_rate"] = float(fee_rate or 0.0)
                run_env["slippage"] = float(slippage or 0.0)
                run_env["catalog_id"] = pack_id
                run_env["param_hash"] = str(param_hash)
                run_env["last_opt"] = float(last_opt or 0.0)
                run_env["runtime_version"] = git_sha
                (state_dir / "run_env.json").write_text(
                    json.dumps(run_env, ensure_ascii=False, indent=2),
                    encoding="utf-8",
                )
                stamp = datetime.utcnow().strftime("%Y%m%d_%H%M%S")
                arc_dir = state_dir / "run_env_archive"
                arc_dir.mkdir(parents=True, exist_ok=True)
                (arc_dir / f"run_env_{stamp}.json").write_text(
                    json.dumps(run_env, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )
            except Exception:
                pass

            try:
                now0 = time.time()
                state_writer._state.agents = {
                    str(sym).upper().strip(): AgentSnapshot(
                        symbol=str(sym).upper().strip(),
                        ready=False,
                        bar_count=0,
                        price=0.0,
                        omega=0.0,
                        leverage=int(leverage),
                        timestamp=now0,
                    )
                    for sym in symbols
                }
            except Exception:
                pass

            state_writer._state.dry_run = dry_run
            state_writer.flush()
            logger.info("[State] Initial flush completed (pre-exchange-setup)")
        except Exception as e:
            logger.warning("[State] Initial flush failed (pre-exchange-setup): %s", e)

        orphan_auto_include = str(os.environ.get("ORPHAN_AUTO_INCLUDE", "1") or "1").strip().lower() not in {"0", "false", "no", "off"}
        orphan_startup_timeout_s = float(os.environ.get("ORPHAN_STARTUP_TIMEOUT_S", "8") or 8)
        if (not dry_run) and orphan_auto_include and client:
            try:
                positions = await asyncio.wait_for(client.get_positions(), timeout=orphan_startup_timeout_s)
                open_syms: set[str] = set()
                for p in (positions or []):
                    try:
                        amt = float(p.get("positionAmt", 0) or 0.0)
                    except (TypeError, ValueError):
                        continue
                    if abs(amt) <= 1e-12:
                        continue
                    sym = str(p.get("symbol") or "").upper().strip()
                    if sym and sym.endswith("USDT"):
                        open_syms.add(sym)
                missing = sorted(open_syms.difference({str(s).upper().strip() for s in symbols}))
                if missing:
                    missing_known = []
                    missing_unknown = []
                    for sym in missing:
                        coin = sym[:-4] if sym.endswith("USDT") else sym
                        if coin in COIN_MAP:
                            missing_known.append(sym)
                        else:
                            missing_unknown.append(sym)
                    if missing_known:
                        orphan_only_symbols = set(missing_known)
                        symbols = list(symbols) + missing_known
                        for sym in missing_known:
                            try:
                                base_coin = sym.replace("USDT", "")
                                trader = build_v5_trader(base_coin, symbol=sym, strategy_paths=strategy_paths)
                                agents[sym] = V5TradingAgent(
                                    symbol=sym,
                                    trader=trader,
                                    binance_client=client,
                                    dry_run=dry_run,
                                    leverage=leverage,
                                    max_notional_usd=max_notional_usd,
                                    risk_usd=risk_usd,
                                    state_writer=state_writer,
                                    orphan_only=True,
                                )
                                logger.info("[%s] V5 orphan-only agent created", sym)
                            except Exception as e:
                                logger.error("[%s] Failed to create orphan-only agent: %s", sym, e)
                        try:
                            state_writer.flush()
                            logger.info("[State] Orphan auto-include applied and flushed: %s", ", ".join(sorted(missing_known)))
                        except Exception as e:
                            logger.warning("[State] Orphan auto-include flush failed: %s", e)
                        logger.warning(
                            "[ORPHAN] Detected %d exchange open positions not in --symbols, auto-including for exit management: %s",
                            len(missing_known),
                            ", ".join(missing_known),
                        )
                    if missing_unknown:
                        logger.error(
                            "[ORPHAN] Exchange has open positions for unknown symbols (no config), manual intervention required: %s",
                            ", ".join(missing_unknown),
                        )
            except Exception as e:
                logger.warning("[ORPHAN] Failed to scan exchange positions at startup: %s", e)

        if (not dry_run) and (not skip_exchange_setup):
            try:
                await client.set_position_mode(hedge_mode=True)
                logger.info("Position mode set: hedge_mode=True")
            except Exception as e:
                logger.warning("set_position_mode(hedge_mode=True): %s", e)

        # Set leverage for all symbols (skip symbols with open positions to preserve GRM leverage)
        if (not dry_run) and (not skip_exchange_setup):
            for sym in symbols:
                try:
                    # Check if symbol has an open position — don't override leverage if so
                    try:
                        pos_info = await client.get_position(sym)
                        pos_amt = float(pos_info.get("positionAmt", 0) or 0) if pos_info else 0
                    except Exception:
                        pos_amt = 0
                    if abs(pos_amt) > 0:
                        current_lev = int(pos_info.get("leverage", leverage)) if pos_info else leverage
                        if int(current_lev) >= int(leverage):
                            logger.info("[%s] Open position detected (amt=%.4f), keeping current leverage=%dx", sym, pos_amt, current_lev)
                            continue
                        try:
                            await client.set_leverage(sym, leverage)
                            logger.warning(
                                "[%s] Open position detected (amt=%.4f), leverage raised from %dx to %dx by config",
                                sym,
                                pos_amt,
                                int(current_lev),
                                int(leverage),
                            )
                        except Exception as e:
                            logger.warning("[%s] set_leverage on open position failed: %s", sym, e)
                        continue
                    try:
                        await client.set_margin_type(sym, margin_type="ISOLATED")
                    except Exception as e:
                        logger.warning("[%s] set_margin_type: %s", sym, e)
                    await client.set_leverage(sym, leverage)
                    logger.info("[%s] Leverage set to %dx", sym, leverage)
                except Exception as e:
                    logger.warning("[%s] set_leverage: %s", sym, e)

        # Load historical data for all agents
        startup_kline_pace_s = 0.2
        for sym, agent in agents.items():
            try:
                klines = await client.get_klines(sym, interval="3m", limit=500)
                trend_klines_1h = await client.get_klines(sym, interval="1h", limit=24 * 30)
                await agent.initialize(klines, trend_klines_1h)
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
                    backfill_symbols = list(agents.keys())  # 启动时回填全部币种
                elif reason == "ws_reconnect":
                    backfill_symbols = _prioritized_backfill_symbols(6)
                else:
                    backfill_symbols = list(agents.keys())
                lookback_sec = float(os.environ.get("TRADE_HISTORY_LOOKBACK_SEC", str(86400 * 7)) or (86400 * 7))
                start_ts = max(float(state_writer._state.system_start_time or 0.0), now_ts - lookback_sec)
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
        state_dir = Path(getattr(state_writer, "_dir", DASHBOARD_STATE_DIR))
        state_json_exists = (state_dir / "state.json").exists()
        stability_fatal = str(os.environ.get("STATE_STABILITY_FATAL", "0") or "0").strip().lower() in {"1", "true", "yes", "y", "on"}
        logger.info("[StateStability] using state_dir: %s", state_dir)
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
                state_dir=state_dir,
                duration_sec=stability_sec,
                check_interval_sec=stability_interval_sec,
            )
            if not stability_result["stable"]:
                logger.error("[StateStability] ❌ 自检失败! 状态落盘不稳定，实盘不安全")
                logger.error("[StateStability] writer_dir=%s，请检查 state.json 写入是否有问题", state_dir)
                if stability_fatal:
                    logger.error("[StateStability] fatal mode enabled, shutting down trading system")
                    if heartbeat_task:
                        heartbeat_task.cancel()
                        try:
                            await heartbeat_task
                        except asyncio.CancelledError:
                            pass
                    return
                logger.warning("[StateStability] non-fatal mode: continuing to run despite stability failure")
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
                    start_ts = max(float(state_writer._state.system_start_time or 0.0), now_ts - lookback_sec)
                    backfill_symbols = list(agents.keys())  # 回填全部币种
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

            poll_enabled = str(os.environ.get("WS_POLL_FALLBACK", "1") or "1").strip().lower() in {"1", "true", "yes", "y", "on"}
            ws_stale_sec = float(os.environ.get("WS_STALE_SEC", "600") or 600)
            poll_interval_sec = float(os.environ.get("WS_POLL_INTERVAL_SEC", "30") or 30)
            poll_limit = int(float(os.environ.get("WS_POLL_LIMIT", "5") or 5))
            if client and poll_enabled:
                now_ms = int(now_ts * 1000)
                for sym, agent in agents.items():
                    if not getattr(agent, "is_ready", False):
                        continue
                    last_poll = float(getattr(agent, "_last_fallback_poll_ts", 0.0) or 0.0)
                    if now_ts - last_poll < poll_interval_sec:
                        continue
                    ws_last = float(getattr(agent, "_ws_last_msg_ts", 0.0) or 0.0)
                    if ws_last > 0 and (now_ts - ws_last) < ws_stale_sec:
                        continue
                    agent._last_fallback_poll_ts = now_ts
                    try:
                        last_ms = int(getattr(agent, "_last_closed_kline_start_ms", 0) or 0)
                        klines = await client.get_klines(sym, interval="3m", limit=poll_limit)
                        closed_new = [
                            k for k in klines
                            if int(k.get("timestamp", 0) or 0) > last_ms
                            and int(k.get("close_time", 0) or 0) <= (now_ms - 1000)
                        ]
                        if closed_new:
                            logger.warning("[WS Fallback] %s polling %d closed klines (ws_stale=%ds)", sym, len(closed_new), int(ws_stale_sec))
                        for k in closed_new:
                            bar = {
                                "timestamp": int(k.get("timestamp", 0) or 0),
                                "open": float(k.get("open", 0) or 0),
                                "high": float(k.get("high", 0) or 0),
                                "low": float(k.get("low", 0) or 0),
                                "close": float(k.get("close", 0) or 0),
                                "volume": float(k.get("volume", 0) or 0),
                                "is_closed": True,
                            }
                            await agent.on_kline(sym, bar)
                    except Exception as e:
                        logger.warning("[WS Fallback] %s poll failed: %s", sym, e)

            if client and private_api_enabled:
                try:
                    if cached_account_info is None or now_ts - last_account_sync_ts >= account_sync_interval_s:
                        cached_account_info = await client.get_account_info()
                        last_account_sync_ts = now_ts
                    account_info = cached_account_info or {}
                    wallet_balance = float(account_info.get("totalWalletBalance", 0)) or 0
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

            # 交易所持仓同步 (所有client模式通用，不区分private_api_enabled)
            exchange_positions = cached_positions or {}
            if client:
                if now_ts - last_position_sync_ts >= position_sync_interval_s or not cached_positions:
                    try:
                        all_positions = await client.get_positions()
                        if state_writer and getattr(state_writer, "_state", None) is not None:
                            state_writer._state.exchange_positions = {
                                str(p.get("symbol")): ExchangePosition(
                                    symbol=str(p.get("symbol", "") or ""),
                                    side=("BUY" if float(p.get("positionAmt", 0) or 0.0) > 0 else "SELL"),
                                    quantity=abs(float(p.get("positionAmt", 0) or 0.0)),
                                    entry_price=float(p.get("entryPrice", 0) or 0.0),
                                    unrealized_pnl=float(p.get("unRealizedProfit", 0) or 0.0),
                                    leverage=int(float(p.get("leverage", 0) or 0.0)),
                                    margin_type=str(p.get("marginType", "") or ""),
                                    isolated_margin=float(p.get("isolatedMargin", 0) or 0.0),
                                    mark_price=float(p.get("markPrice", 0) or 0.0),
                                    liquidation_price=float(p.get("liquidationPrice", 0) or 0.0),
                                    update_time=float(p.get("updateTime", 0) or 0.0),
                                )
                                for p in all_positions
                                if abs(float(p.get("positionAmt", 0) or 0.0)) > 1e-12
                            }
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
                            trend_klines_1h = await client.get_klines(agent.symbol, interval="1h", limit=24 * 30)
                            await agent.initialize(klines, trend_klines_1h)
                            await asyncio.sleep(recovery_init_pace_s)
                        except Exception as e:
                            logger.warning("[%s] recovery initialize failed: %s", agent.symbol, e)
                    last_recovery_init_ts = now_ts

            active_symbols = set(agents.keys())
            
            for sym, agent in agents.items():
                try:
                    status = agent.get_status()
                    last_reject_reason = ""
                    if state_writer and getattr(state_writer, "_state", None):
                        for _sig in reversed(state_writer._state.signals):
                            if _sig.symbol != sym:
                                continue
                            if str(getattr(_sig, "action", "") or "").lower() in {"rejected", "cooldown", "pending", "filtered"}:
                                last_reject_reason = str(getattr(_sig, "reject_reason", "") or "")
                                break
                    if not last_reject_reason:
                        last_reject_reason = str((status.get("v5_state", {}) or {}).get("last_open_block_reason", "") or "")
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
                            agent._exchange_desync_miss_count = 0
                        else:
                            exchange_position_open = False

                    if exchange_position_open is False and status.get("position_open"):
                        recent_fill_grace_sec = float(os.environ.get("EXCHANGE_DESYNC_GRACE_SEC", "90") or 90)
                        if (time.time() - float(getattr(agent, "_last_open_fill_ts", 0.0) or 0.0)) < recent_fill_grace_sec:
                            agent._exchange_desync_miss_count = 0
                            logger.info(
                                "[%s] Desync check skipped: within recent fill grace window (%.0fs)",
                                sym,
                                recent_fill_grace_sec,
                            )
                        else:
                            confirmed_missing = True
                            if client and private_api_enabled:
                                try:
                                    direct_pos = await client.get_position(sym)
                                    if direct_pos and abs(float(direct_pos.get("positionAmt", 0) or 0.0)) > 1e-12:
                                        confirmed_missing = False
                                        exchange_position_open = True
                                        exchange_position_side = "BUY" if float(direct_pos.get("positionAmt", 0) or 0.0) > 0 else "SELL"
                                        exchange_position_qty = abs(float(direct_pos.get("positionAmt", 0) or 0.0))
                                        exchange_entry_price = float(direct_pos.get("entryPrice", 0) or 0.0)
                                        exchange_upnl = float(direct_pos.get("unRealizedProfit", 0) or 0.0)
                                        exchange_leverage = int(direct_pos.get("leverage", 0) or 0)
                                        exchange_update_time = float(direct_pos.get("updateTime", 0) or 0.0)
                                        logger.warning("[%s] Desync cleared by direct exchange recheck: exchange position still exists", sym)
                                except Exception as e:
                                    confirmed_missing = False
                                    logger.warning("[%s] direct get_position recheck failed during desync handling: %s", sym, e)
                            if sym not in agent.trader._desync_fix_count:
                                agent.trader._desync_fix_count = {}
                            if confirmed_missing and agent.trader._desync_fix_count.get(sym, 0) < 3:
                                logger.warning(
                                    "[%s] Position desync confirmed by direct recheck: internal=OPEN exchange=NONE. Clearing local ghost position immediately.",
                                    sym,
                                )
                                sync_local_position = dict(position or {}) if position else {}
                                fallback_exit_price = float(last_price or 0.0)
                                fallback_outcome = "sl"
                                if client and sync_local_position:
                                    try:
                                        fallback_outcome, fallback_exit_price = await agent._infer_sync_outcome(sync_local_position, fallback_exit_price)
                                        await agent._record_sync_trade(fallback_outcome, sync_local_position, fallback_exit_price)
                                        logger.info(
                                            "[%s] Desync fallback sync trade recorded before local flatten: outcome=%s exit=%.8f",
                                            sym,
                                            fallback_outcome,
                                            fallback_exit_price,
                                        )
                                    except Exception as e:
                                        logger.warning("[%s] Desync fallback sync trade failed: %s", sym, e)
                                try:
                                    agent.trader.force_flatten()
                                    agent.trader.confirm_flatten_complete()
                                    agent.trader._desync_fix_count[sym] = agent.trader._desync_fix_count.get(sym, 0) + 1
                                    agent._exchange_desync_miss_count = 0
                                except Exception as e:
                                    logger.warning("[%s] force_flatten failed: %s", sym, e)
                                status["position_open"] = False
                                status["position_side"] = "NONE"
                                status["position_pnl"] = 0.0
                                agent.state.position_open = False
                                agent.state.entry_price = 0.0
                                agent.state.unrealized_pnl = 0.0
                                if state_writer and client:
                                    try:
                                        lookback_s = float(os.environ.get("TRADE_SYNC_LOOKBACK_SEC", "3600") or 3600)
                                        now_ts = time.time()
                                        start_ts = max(float(state_writer._state.system_start_time or 0.0), now_ts - lookback_s)
                                        added = await _backfill_trade_history_from_exchange(
                                            state_writer, client, [sym], start_ts,
                                        )
                                        if added > 0:
                                            for t in reversed(state_writer._state.trades):
                                                if t.symbol != sym:
                                                    continue
                                                if float(t.closed_at or 0.0) < now_ts - 120:
                                                    break
                                                if not str(getattr(t, "exit_reason_cn", "") or "").strip() or str(getattr(t, "exit_reason_cn", "") or "") == "历史补账":
                                                    t.exit_reason_cn = "交易所侧平仓同步"
                                            state_writer.flush()
                                        logger.info("[%s] Desync trade backfill: %d trades synced to dashboard", sym, added)
                                    except Exception as e:
                                        logger.warning("[%s] Desync trade backfill failed: %s", sym, e)
                            elif confirmed_missing:
                                logger.warning("[%s] Desync already fixed %d times, skipping", sym, agent.trader._desync_fix_count.get(sym, 0))
                                logger.error("[%s] CRITICAL: Desync repeated %d times, requires manual review!", sym, agent.trader._desync_fix_count.get(sym, 0))

                    if exchange_position_open and not bool(status.get("position_open")):
                        try:
                            await agent._adopt_exchange_orphan_position(
                                pos or {},
                                protective_orders=[],
                            )
                            status = agent.get_status()
                            v5_state = status.get("v5_state", {})
                            position = v5_state.get("position") or {}
                        except Exception as e:
                            logger.warning("[%s] heartbeat orphan adoption failed: %s", sym, e)

                    if exchange_position_open:
                        status["position_open"] = True
                        status["position_side"] = exchange_position_side or status.get("position_side")
                        status["position_pnl"] = exchange_upnl if exchange_upnl is not None else status.get("position_pnl")
                        agent._exchange_desync_miss_count = 0
                    if not status.get("position_open"):
                        status["position_side"] = "NONE"

                    try:
                        hermes_enabled = str(os.environ.get("V5_HERMES_STOPLOSS_ENABLE", "0") or "0").strip().lower() in {"1", "true", "yes", "y", "on"}
                        if hermes_enabled and (not dry_run) and client and private_api_enabled and bool(status.get("position_open")) and exchange_position_open and pos:
                            mp = float(pos.get("mark_price", pos.get("markPrice", 0.0)) or 0.0)
                            if mp <= 0:
                                mp = float(last_price or 0.0)
                            if mp > 0:
                                evts = agent.trader.maybe_hermes_stoploss_audit_by_mark(mark_price=mp, now_ts=time.time())
                                for _evt in evts:
                                    await agent._process_event(_evt)
                        if (not dry_run) and client and private_api_enabled and bool(status.get("position_open")) and exchange_position_open and pos:
                            mp = float(pos.get("mark_price", pos.get("markPrice", 0.0)) or 0.0)
                            if mp <= 0:
                                mp = float(last_price or 0.0)
                            if mp > 0:
                                evts = agent.trader.maybe_profit_protect_by_mark(mark_price=mp, now_ts=time.time())
                                for _evt in evts:
                                    await agent._process_event(_evt)
                        if (not dry_run) and client and private_api_enabled and bool(status.get("position_open")) and exchange_position_open and pos:
                            mp = float(pos.get("mark_price", pos.get("markPrice", 0.0)) or 0.0)
                            if mp <= 0:
                                mp = float(last_price or 0.0)
                            if mp > 0:
                                evts = agent.trader.maybe_hermes_takeprofit_audit_by_mark(mark_price=mp, now_ts=time.time())
                                for _evt in evts:
                                    await agent._process_event(_evt)
                    except Exception as e:
                        logger.warning("[%s] heartbeat hermes audit failed: %s", sym, e)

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
                    has_protective_orders = False
                    current_position_side = str(status.get("position_side", "NONE") or "NONE").upper()
                    if current_position_side == "LONG":
                        current_position_side = "BUY"
                    elif current_position_side == "SHORT":
                        current_position_side = "SELL"
                    # 优先使用交易所实际杠杆，其次使用agent动态计算的杠杆，最后使用默认值
                    agent_leverage = exchange_leverage if exchange_leverage and exchange_leverage > 0 else (agent.leverage if agent.leverage and agent.leverage > 0 else default_leverage)
                    restore_cooldown_s = float(os.environ.get("PROTECTIVE_RESTORE_COOLDOWN_S", "180") or 180)
                    last_restore_ts = float(getattr(agent, "_last_protective_restore_ts", 0.0) or 0.0)
                    if status["position_open"] and (position or exchange_position_open):
                        position_sl = float(position.get("stop_loss", 0.0) or 0.0) if position else 0.0
                        if client and private_api_enabled:
                            try:
                                open_orders = await client.get_open_orders(sym)
                                open_algo_orders = await client.get_open_algo_orders(sym)
                                protective_orders = []
                                protective_orders.extend(
                                    o for o in open_orders
                                    if agent._is_stop_like_order(o)
                                )
                                protective_orders.extend(
                                    o for o in open_algo_orders
                                    if agent._is_stop_like_order(o)
                                )
                                stop_candidates = []
                                for _order in protective_orders:
                                    stop_price = float(_order.get("stopPrice", _order.get("triggerPrice", 0.0)) or 0.0)
                                    if stop_price > 0:
                                        stop_candidates.append(stop_price)
                                if last_price and last_price > 0:
                                    if current_position_side == "BUY":
                                        stop_candidates = [p for p in stop_candidates if p < float(last_price)]
                                    elif current_position_side == "SELL":
                                        stop_candidates = [p for p in stop_candidates if p > float(last_price)]
                                restore_side = "SELL" if current_position_side == "BUY" else "BUY"
                                restore_position_side = "LONG" if current_position_side == "BUY" else "SHORT"
                                has_protective_orders = agent._has_matching_stop_order(
                                    protective_orders,
                                    side=restore_side,
                                    position_side=restore_position_side,
                                    stop_price=position_sl,
                                    quantity=(exchange_position_qty if exchange_position_qty and exchange_position_qty > 0 else float(position.get("entry_qty", 0.0) or 0.0) if position else 0.0),
                                ) or len(stop_candidates) > 0
                                if stop_candidates:
                                    if position_sl <= 0 and current_position_side == "BUY":
                                        position_sl = min(stop_candidates)
                                    elif position_sl <= 0 and current_position_side == "SELL":
                                        position_sl = max(stop_candidates)
                            except Exception as e:
                                logger.debug("[%s] Failed to infer position_sl from exchange protective orders: %s", sym, e)
                        if last_price and last_price > 0 and position_sl > 0:
                            if current_position_side == "BUY" and position_sl >= float(last_price):
                                position_sl = 0.0
                                has_protective_orders = False
                            elif current_position_side == "SELL" and position_sl <= float(last_price):
                                position_sl = 0.0
                                has_protective_orders = False
                        entry_price = exchange_entry_price if exchange_entry_price and exchange_entry_price > 0 else float(position.get("entry_price", 0.0) or 0.0) if position else 0.0
                        qty = exchange_position_qty if exchange_position_qty and exchange_position_qty > 0 else float(position.get("entry_qty", 0.0) or 0.0) if position else 0.0
                        if entry_price > 0 and qty > 0:
                            notional_value = abs(entry_price * qty)
                            margin_used = notional_value / agent_leverage
                        if (
                            client
                            and private_api_enabled
                            and exchange_position_open
                            and qty > 0
                            and not has_protective_orders
                            and (now_ts - last_restore_ts) >= restore_cooldown_s
                        ):
                            try:
                                if position_sl <= 0 and entry_price > 0:
                                    atr = float(getattr(agent.trader, "_cur_atr", float("nan")) or float("nan"))
                                    if not math.isnan(atr) and atr > 0:
                                        side_obj = Side.LONG if current_position_side == "BUY" else Side.SHORT
                                        sd = atr * float(getattr(agent.trader, "atr_sl", 0.0) or 0.0)
                                        if sd > 0:
                                            sl_guess = (entry_price - sd) if side_obj == Side.LONG else (entry_price + sd)
                                            calibrated_sl, _, _, _ = agent.trader.calibrate_stop_loss(
                                                float(entry_price), side_obj, float(sl_guess), leverage=float(agent_leverage)
                                            )
                                            if calibrated_sl > 0:
                                                position_sl = float(calibrated_sl)
                                restore_side = "SELL" if current_position_side == "BUY" else "BUY"
                                restore_position_side = "LONG" if current_position_side == "BUY" else "SHORT"
                                if position_sl > 0:
                                    restore_order = await client.place_stop_market_order(
                                        symbol=sym,
                                        side=restore_side,
                                        quantity=qty,
                                        stop_price=position_sl,
                                        position_side=restore_position_side,
                                    )
                                    if restore_order.error:
                                        logger.error("[%s] PROTECTIVE STOP RESTORE failed: %s", sym, restore_order.error)
                                        close_result = await client.close_position(sym)
                                        if close_result and close_result.error:
                                            logger.error("[%s] Emergency close after restore failure failed: %s", sym, close_result.error)
                                    else:
                                        has_protective_orders = True
                                        agent._last_protective_restore_ts = now_ts
                                        logger.warning(
                                            "[%s] PROTECTIVE STOP RESTORED: id=%s side=%s qty=%.8f stop=%.8f",
                                            sym,
                                            restore_order.order_id,
                                            restore_side,
                                            qty,
                                            position_sl,
                                        )
                                else:
                                    logger.error("[%s] No stop_loss available to restore; emergency closing position", sym)
                                    close_result = await client.close_position(sym)
                                    if close_result and close_result.error:
                                        logger.error("[%s] Emergency close failed: %s", sym, close_result.error)
                            except Exception as e:
                                logger.error("[%s] PROTECTIVE STOP RESTORE exception: %s", sym, e)
                        elif (
                            client
                            and private_api_enabled
                            and exchange_position_open
                            and position_sl > 0
                            and qty > 0
                            and not has_protective_orders
                            and (now_ts - last_restore_ts) < restore_cooldown_s
                        ):
                            logger.warning(
                                "[%s] PROTECTIVE STOP RESTORE skipped by cooldown: remaining=%.1fs",
                                sym,
                                restore_cooldown_s - (now_ts - last_restore_ts),
                            )
                        pnl_r = 0.0
                        if exchange_upnl is not None:
                            risk_usd = abs(entry_price - position_sl) * qty if entry_price > 0 and position_sl > 0 and qty > 0 else 0.0
                            if risk_usd > 1e-12:
                                pnl_r = float(exchange_upnl) / risk_usd
                            elif margin_used > 1e-12:
                                pnl_r = float(exchange_upnl) / margin_used

                    position_side = str(status.get("position_side", "NONE") or "NONE").upper()
                    if position_side == "LONG":
                        position_side = "BUY"
                    elif position_side == "SHORT":
                        position_side = "SELL"

                    consecutive_sl = 0
                    cooldown_active = False
                    enriched_v5_state = _ensure_entry_time(
                        _merge_live_position_into_state(
                            status.get("v5_state", {}),
                            exchange_position_open=exchange_position_open,
                            exchange_entry_price=exchange_entry_price,
                            exchange_position_qty=exchange_position_qty,
                            exchange_position_side=exchange_position_side,
                            exchange_update_time=exchange_update_time,
                            position_sl=position_sl,
                        ),
                        exchange_update_time,
                    )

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
                        last_reject_reason=last_reject_reason,
                        v5_state=enriched_v5_state,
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

        except Exception as e:
            logger.exception("Heartbeat loop failed: %s", e)
        finally:
            try:
                state_writer._state.dry_run = dry_run
                state_writer.flush()
            except Exception as e:
                logger.error("State flush failed: %s", e)
            logger.info("-" * 40)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="V5 Trading System")
    parser.add_argument(
        "--reset",
        action="store_true",
        help="Clear local dashboard/trade history state and restart tracking from now",
    )
    parser.add_argument(
        "--reset-history-keep-positions",
        action="store_true",
        help="Clear historical trades/signals/statistics but preserve current position snapshots and balances",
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
        help="Trading symbols (default: curated 24-symbol pool)",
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
        default=float(os.environ.get("MAX_NOTIONAL_USD_PER_TRADE", "0") or 0),
        help="Optional max notional per trade in USDT (default: 0 = disabled; or set MAX_NOTIONAL_USD_PER_TRADE)",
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

    if args.reset_history_keep_positions:
        try:
            _reset_history_keep_positions()
        except Exception as e:
            logger.error("History reset failed: %s", e)
            raise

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

    if float(args.max_notional_usd or 0.0) <= 0:
        args.max_notional_usd = 0.0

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
