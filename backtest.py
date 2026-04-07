"""
6celue Trading System — Historical Backtest Engine

Fetches 4 years of 3-minute klines from Binance public API,
replays them through the full signal + strategy pipeline,
and computes performance metrics with compound interest.

Usage:
    python backtest.py [--initial-balance 10000] [--years 4]
"""

from __future__ import annotations

import argparse
import asyncio
import copy
import logging
import math
import time as _time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from typing import Any

import csv
import io
import zipfile

import aiohttp
import numpy as np

from core.logic_alignment import SignalResult, SignalType, TradeSide, compute_signal
from core.physics_engine import PhysicsEngine, PhysicsSnapshot
from core.truth import (
    ATR_MULTIPLIER,
    BAR_SECONDS_3M,
    BASE_POSITION_SIZE,
    DEFAULT_LEVERAGE,
    OMEGA_COLLAPSE_THRESHOLD,
    OMEGA_COLLAPSE_WINDOW_MIN,
    OMEGA_VACUUM_THRESHOLD,
    STREAK_COOLDOWN_BTC,
    STREAK_COOLDOWN_DEFAULT,
)
from risk.position_sizer import PositionParams, PositionResult, compute_position
from strategies.base import Verdict
from strategies.btc01_filter import Btc01Config, Btc01FilterStrategy
from strategies.interceptor import InterceptorStrategy
from strategies.omega_weights import OmegaWeightsStrategy
from strategies.evolution_engine import EvolutionEngineStrategy
from strategies.pnl_manager import PnlManagerStrategy
from strategies.year1_opt_filter import Year1OptFilterStrategy

logging.basicConfig(level=logging.WARNING, format="%(message)s")
logger = logging.getLogger("backtest")
logger.setLevel(logging.INFO)

SYMBOLS = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "DOGEUSDT"]
KLINE_INTERVAL = "3m"
KLINE_MS = 3 * 60 * 1000  # 3 minutes in milliseconds

# Binance API limits
MAX_KLINES_PER_REQUEST = 1500
RATE_LIMIT_DELAY = 0.15  # seconds between requests


# ── Data structures ──────────────────────────────────────────────────────

@dataclass
class BacktestTrade:
    symbol: str = ""
    side: str = ""  # BUY or SELL
    entry_price: float = 0.0
    exit_price: float = 0.0
    quantity: float = 0.0
    pnl_usd: float = 0.0
    outcome: str = ""  # "tp", "sl", "omega_collapse"
    opened_at: float = 0.0
    closed_at: float = 0.0
    signal_type: str = ""


@dataclass
class BacktestPosition:
    is_open: bool = False
    side: str = ""
    entry_price: float = 0.0
    quantity: float = 0.0
    remaining_quantity: float = 0.0
    stop_loss: float = 0.0
    take_profit_targets: list[float] = field(default_factory=list)
    tp_tiers_hit: list[bool] = field(default_factory=list)
    opened_at: float = 0.0
    signal_type: str = ""
    partial_pnl_accum: float = 0.0  # Accumulated PnL from partial closes (Tier 1)


@dataclass
class SymbolState:
    """Per-symbol backtest state."""
    engine: PhysicsEngine = field(default_factory=PhysicsEngine)
    position: BacktestPosition = field(default_factory=BacktestPosition)
    omega_history: list[float] = field(default_factory=list)
    consecutive_sl: int = 0
    cooldown_until_ts: float = 0.0
    trades: list[BacktestTrade] = field(default_factory=list)
    strategies: list[Any] = field(default_factory=list)


# ── Binance data.binance.vision kline fetcher ────────────────────────────

BASE_DATA_URL = "https://data.binance.vision/data/futures/um/monthly/klines"


async def fetch_monthly_zip(
    session: aiohttp.ClientSession,
    symbol: str,
    interval: str,
    year: int,
    month: int,
) -> list[dict]:
    """Download one monthly kline ZIP from data.binance.vision and parse CSV."""
    url = f"{BASE_DATA_URL}/{symbol}/{interval}/{symbol}-{interval}-{year}-{month:02d}.zip"
    bars: list[dict] = []

    for attempt in range(3):
        try:
            async with session.get(url, timeout=aiohttp.ClientTimeout(total=120)) as resp:
                if resp.status == 404:
                    logger.warning("[%s] No data for %d-%02d (404)", symbol, year, month)
                    return bars
                if resp.status == 429:
                    await asyncio.sleep(5)
                    continue
                resp.raise_for_status()
                raw = await resp.read()
                break
        except Exception as e:
            if attempt == 2:
                logger.error("[%s] Failed %d-%02d: %s", symbol, year, month, e)
                return bars
            await asyncio.sleep(2 ** attempt)
    else:
        return bars

    # Unzip in memory and parse CSV
    try:
        with zipfile.ZipFile(io.BytesIO(raw)) as zf:
            for name in zf.namelist():
                if name.endswith(".csv"):
                    with zf.open(name) as f:
                        reader = csv.reader(io.TextIOWrapper(f, encoding="utf-8"))
                        for row in reader:
                            if len(row) < 6:
                                continue
                            # Skip header row
                            if row[0] == "open_time":
                                continue
                            try:
                                raw_ts = int(row[0])
                                # Normalize µs timestamps (16 digits) to ms (13 digits)
                                if raw_ts > 1e15:
                                    raw_ts = raw_ts // 1000
                                bars.append({
                                    "timestamp": raw_ts,
                                    "open": float(row[1]),
                                    "high": float(row[2]),
                                    "low": float(row[3]),
                                    "close": float(row[4]),
                                    "volume": float(row[5]),
                                })
                            except (ValueError, IndexError):
                                continue
    except zipfile.BadZipFile:
        logger.error("[%s] Bad zip for %d-%02d", symbol, year, month)

    return bars


async def fetch_klines_vision(
    symbol: str,
    interval: str,
    start_dt: datetime,
    end_dt: datetime,
) -> list[dict]:
    """Fetch all klines for a symbol from data.binance.vision monthly archives."""
    all_bars: list[dict] = []
    start_ms = int(start_dt.timestamp() * 1000)
    end_ms = int(end_dt.timestamp() * 1000)

    # Build list of (year, month) to fetch
    months_to_fetch: list[tuple[int, int]] = []
    cur = start_dt.replace(day=1)
    while cur < end_dt:
        months_to_fetch.append((cur.year, cur.month))
        # Next month
        if cur.month == 12:
            cur = cur.replace(year=cur.year + 1, month=1)
        else:
            cur = cur.replace(month=cur.month + 1)

    logger.info("[%s] Fetching %d monthly archives...", symbol, len(months_to_fetch))

    async with aiohttp.ClientSession() as session:
        # Fetch 3 months concurrently
        sem = asyncio.Semaphore(3)

        async def _fetch(ym: tuple[int, int]) -> list[dict]:
            async with sem:
                bars = await fetch_monthly_zip(session, symbol, interval, ym[0], ym[1])
                if bars:
                    logger.info("[%s] %d-%02d: %d bars", symbol, ym[0], ym[1], len(bars))
                return bars

        results = await asyncio.gather(*[_fetch(ym) for ym in months_to_fetch])

    for monthly_bars in results:
        all_bars.extend(monthly_bars)

    # Sort by timestamp and filter to exact range
    all_bars.sort(key=lambda b: b["timestamp"])
    all_bars = [b for b in all_bars if start_ms <= b["timestamp"] <= end_ms]

    return all_bars


async def fetch_all_symbols(
    symbols: list[str], start_dt: datetime, end_dt: datetime
) -> dict[str, list[dict]]:
    """Fetch klines for all symbols concurrently (2 at a time)."""
    result: dict[str, list[dict]] = {}
    sem = asyncio.Semaphore(2)

    async def _fetch_one(sym: str) -> None:
        async with sem:
            logger.info("[%s] Fetching klines...", sym)
            bars = await fetch_klines_vision(sym, KLINE_INTERVAL, start_dt, end_dt)
            result[sym] = bars
            days = len(bars) * 3 / 60 / 24
            logger.info("[%s] Fetched %d bars (%.1f days)", sym, len(bars), days)

    await asyncio.gather(*[_fetch_one(sym) for sym in symbols])
    return result


# ── Strategy pipeline (backtest-adapted) ─────────────────────────────────

def create_strategies() -> list:
    """Create strategy instances for backtest (all 6 strategies)."""
    return [
        Btc01FilterStrategy(),
        Year1OptFilterStrategy(),
        InterceptorStrategy(),
        OmegaWeightsStrategy(),
        EvolutionEngineStrategy(),
        PnlManagerStrategy(),
    ]


def evaluate_strategies_at_time(
    strategies: list,
    signal: SignalResult,
    snapshot: PhysicsSnapshot,
    symbol: str,
    bar_timestamp_s: float,
) -> tuple[bool, float, float, list[float]]:
    """
    Run signal through strategy pipeline using historical bar time.
    Returns: (passed, position_multiplier, adjusted_stop_loss, take_profit_targets)
    """
    position_multiplier = 1.0
    adjusted_stop_loss = signal.stop_loss
    take_profit_targets: list[float] = []

    # Override time.gmtime AND time.time to use bar timestamp so that
    # hour/dow filters (gmtime) and InterceptorStrategy's impulse window
    # (time.time) both operate on historical bar time, not wall-clock.
    import time
    original_gmtime = time.gmtime
    original_time = time.time

    def mock_gmtime(secs=None):
        return original_gmtime(bar_timestamp_s)

    def mock_time() -> float:
        return bar_timestamp_s

    time.gmtime = mock_gmtime  # type: ignore
    time.time = mock_time  # type: ignore

    try:
        for strategy in strategies:
            verdict = strategy.evaluate(signal, snapshot, symbol, context={})
            if verdict.verdict == Verdict.REJECT:
                return False, 0.0, 0.0, []
            position_multiplier *= verdict.position_multiplier
            if verdict.adjusted_stop_loss is not None:
                adjusted_stop_loss = verdict.adjusted_stop_loss
            if verdict.take_profit_targets:
                take_profit_targets = verdict.take_profit_targets
    finally:
        time.gmtime = original_gmtime  # type: ignore
        time.time = original_time  # type: ignore

    return True, position_multiplier, adjusted_stop_loss, take_profit_targets


# ── Backtest engine ──────────────────────────────────────────────────────

def streak_params(symbol: str) -> tuple[int, int]:
    base = symbol.upper().replace("USDT", "")
    if base == "BTC":
        return STREAK_COOLDOWN_BTC
    return STREAK_COOLDOWN_DEFAULT


def can_enter(state: SymbolState, bar_ts: float) -> bool:
    """Check cooldown."""
    if state.cooldown_until_ts > 0 and bar_ts < state.cooldown_until_ts:
        return False
    if state.cooldown_until_ts > 0 and bar_ts >= state.cooldown_until_ts:
        state.cooldown_until_ts = 0.0
        state.consecutive_sl = 0
    return True


def record_outcome(state: SymbolState, symbol: str, outcome: str, bar_ts: float) -> None:
    """Record trade outcome for streak tracking."""
    if outcome in ("sl", "omega_collapse"):
        state.consecutive_sl += 1
        threshold, cooldown_bars = streak_params(symbol)
        if state.consecutive_sl >= threshold:
            cooldown_seconds = cooldown_bars * BAR_SECONDS_3M
            state.cooldown_until_ts = bar_ts + cooldown_seconds
    elif outcome in ("tp", "breakeven"):
        # A breakeven SL after Tier 1 partial profit is net-profitable;
        # reset the streak counter just like a take-profit.
        state.consecutive_sl = 0
        state.cooldown_until_ts = 0.0


def detect_omega_collapse(omega_history: list[float]) -> bool:
    if len(omega_history) < OMEGA_COLLAPSE_WINDOW_MIN:
        return False
    recent = omega_history[-OMEGA_COLLAPSE_WINDOW_MIN:]
    if len(recent) < 2:
        return False
    peak = max(recent[:-1])
    current = recent[-1]
    return peak >= OMEGA_VACUUM_THRESHOLD and current <= OMEGA_COLLAPSE_THRESHOLD


def run_backtest(
    all_bars: dict[str, list[dict]],
    initial_balance: float,
    leverage: int = DEFAULT_LEVERAGE,
    risk_per_trade_pct: float = 0.015,
    max_trade_pct: float = 0.25,
) -> dict[str, Any]:
    """
    Run the full backtest across all symbols.
    Uses compound interest: balance grows/shrinks with each trade.
    """
    balance = initial_balance
    n_symbols = len(SYMBOLS)
    states: dict[str, SymbolState] = {}
    all_trades: list[BacktestTrade] = []
    
    # Equity curve for drawdown calculation
    equity_curve: list[tuple[float, float]] = []  # (timestamp, balance)
    
    # Per-year tracking
    year_start_balance: dict[int, float] = {}
    year_end_balance: dict[int, float] = {}
    year_trades: dict[int, list[BacktestTrade]] = defaultdict(list)
    
    # Initialize symbol states
    for sym in SYMBOLS:
        st = SymbolState()
        st.strategies = create_strategies()
        states[sym] = st

    # Find global time range
    all_timestamps: list[int] = []
    for sym in SYMBOLS:
        if sym in all_bars and all_bars[sym]:
            all_timestamps.extend(b["timestamp"] for b in all_bars[sym])
    
    if not all_timestamps:
        logger.error("No data available!")
        return {}

    # Create per-symbol bar index for efficient lookup
    sym_bars: dict[str, list[dict]] = {}
    sym_idx: dict[str, int] = {}
    for sym in SYMBOLS:
        bars = sorted(all_bars.get(sym, []), key=lambda b: b["timestamp"])
        sym_bars[sym] = bars
        sym_idx[sym] = 0

    # Collect all unique timestamps across all symbols
    ts_set: set[int] = set()
    for sym in SYMBOLS:
        for bar in sym_bars.get(sym, []):
            ts_set.add(bar["timestamp"])
    sorted_timestamps = sorted(ts_set)
    
    total_bars = len(sorted_timestamps)
    logger.info("Backtest: %d unique timestamps, balance=$%.2f", total_bars, balance)

    # Build timestamp->bar mapping per symbol
    sym_bar_map: dict[str, dict[int, dict]] = {}
    for sym in SYMBOLS:
        sym_bar_map[sym] = {b["timestamp"]: b for b in sym_bars.get(sym, [])}

    processed = 0
    last_log = 0

    for ts in sorted_timestamps:
        bar_ts_s = ts / 1000.0  # Convert ms to seconds
        bar_dt = datetime.fromtimestamp(bar_ts_s, tz=timezone.utc)
        year = bar_dt.year

        # Track year boundaries
        if year not in year_start_balance:
            year_start_balance[year] = balance

        for sym in SYMBOLS:
            bar = sym_bar_map[sym].get(ts)
            if bar is None:
                continue

            st = states[sym]
            
            # Feed bar to physics engine
            snapshot = st.engine.update(bar)
            
            # Need at least 100 bars before trading
            if st.engine.bar_count < 100:
                continue

            # Monitor open position
            if st.position.is_open:
                current_price = snapshot.close
                
                # Track omega for collapse detection
                st.omega_history.append(snapshot.omega)
                if len(st.omega_history) > 20:
                    st.omega_history = st.omega_history[-20:]

                # Omega collapse check
                if detect_omega_collapse(st.omega_history):
                    # Close position
                    if st.position.side == "BUY":
                        pnl = (current_price - st.position.entry_price) * st.position.remaining_quantity
                    else:
                        pnl = (st.position.entry_price - current_price) * st.position.remaining_quantity
                    
                    trade = BacktestTrade(
                        symbol=sym, side=st.position.side,
                        entry_price=st.position.entry_price, exit_price=current_price,
                        quantity=st.position.quantity, pnl_usd=pnl + st.position.partial_pnl_accum,
                        outcome="omega_collapse",
                        opened_at=st.position.opened_at, closed_at=bar_ts_s,
                        signal_type=st.position.signal_type,
                    )
                    st.trades.append(trade)
                    all_trades.append(trade)
                    year_trades[year].append(trade)
                    balance += pnl
                    record_outcome(st, sym, "omega_collapse", bar_ts_s)
                    st.position = BacktestPosition()
                    st.omega_history.clear()
                    continue

                # Stop-loss check
                sl_hit = False
                if st.position.side == "BUY" and current_price <= st.position.stop_loss:
                    sl_hit = True
                elif st.position.side == "SELL" and current_price >= st.position.stop_loss:
                    sl_hit = True

                if sl_hit:
                    if st.position.side == "BUY":
                        pnl = (st.position.stop_loss - st.position.entry_price) * st.position.remaining_quantity
                    else:
                        pnl = (st.position.entry_price - st.position.stop_loss) * st.position.remaining_quantity
                    # Include accumulated partial PnL in the trade record
                    total_pnl = pnl + st.position.partial_pnl_accum
                    # If we had partial profit (Tier 1), this is a breakeven/profitable trade
                    outcome = "breakeven" if st.position.partial_pnl_accum > 0 and total_pnl >= 0 else "sl"
                    trade = BacktestTrade(
                        symbol=sym, side=st.position.side,
                        entry_price=st.position.entry_price, exit_price=st.position.stop_loss,
                        quantity=st.position.quantity, pnl_usd=total_pnl,
                        outcome=outcome,
                        opened_at=st.position.opened_at, closed_at=bar_ts_s,
                        signal_type=st.position.signal_type,
                    )
                    st.trades.append(trade)
                    all_trades.append(trade)
                    year_trades[year].append(trade)
                    balance += pnl
                    record_outcome(st, sym, outcome, bar_ts_s)
                    st.position = BacktestPosition()
                    st.omega_history.clear()
                    continue

                # Tiered take-profit check
                for i, tp in enumerate(st.position.take_profit_targets):
                    if i >= len(st.position.tp_tiers_hit) or st.position.tp_tiers_hit[i]:
                        continue
                    
                    tp_hit = False
                    if st.position.side == "BUY" and current_price >= tp:
                        tp_hit = True
                    elif st.position.side == "SELL" and current_price <= tp:
                        tp_hit = True

                    if tp_hit:
                        st.position.tp_tiers_hit[i] = True
                        if i == 0:
                            # Tier 1: reduce 30%, move SL to entry
                            reduce_qty = st.position.quantity * 0.30
                            if reduce_qty > 0 and st.position.remaining_quantity > reduce_qty:
                                # Partial close PnL
                                if st.position.side == "BUY":
                                    partial_pnl = (current_price - st.position.entry_price) * reduce_qty
                                else:
                                    partial_pnl = (st.position.entry_price - current_price) * reduce_qty
                                balance += partial_pnl
                                st.position.partial_pnl_accum += partial_pnl
                                st.position.remaining_quantity -= reduce_qty
                                st.position.stop_loss = st.position.entry_price  # breakeven
                        else:
                            # Tier 2+: close all remaining
                            if st.position.side == "BUY":
                                pnl = (current_price - st.position.entry_price) * st.position.remaining_quantity
                            else:
                                pnl = (st.position.entry_price - current_price) * st.position.remaining_quantity
                            
                            # Include accumulated partial PnL in the trade record
                            total_pnl = pnl + st.position.partial_pnl_accum
                            trade = BacktestTrade(
                                symbol=sym, side=st.position.side,
                                entry_price=st.position.entry_price, exit_price=current_price,
                                quantity=st.position.quantity, pnl_usd=total_pnl,
                                outcome="tp",
                                opened_at=st.position.opened_at, closed_at=bar_ts_s,
                                signal_type=st.position.signal_type,
                            )
                            st.trades.append(trade)
                            all_trades.append(trade)
                            year_trades[year].append(trade)
                            balance += pnl
                            record_outcome(st, sym, "tp", bar_ts_s)
                            st.position = BacktestPosition()
                            st.omega_history.clear()
                            break

                continue  # Don't evaluate new signals while in position

            # No position: compute signal and evaluate
            signal = compute_signal(snapshot)
            if not signal.is_actionable:
                continue

            # Cooldown check
            if not can_enter(st, bar_ts_s):
                continue

            # Run strategy pipeline with historical time
            passed, pos_mult, adj_sl, tp_targets = evaluate_strategies_at_time(
                st.strategies, signal, snapshot, sym, bar_ts_s,
            )
            if not passed:
                continue

            # Compute position size
            per_coin_balance = balance / n_symbols
            pos_params = PositionParams(
                symbol=sym,
                side=signal.side.value,
                entry_price=signal.entry_price,
                stop_loss=adj_sl,
                available_balance=per_coin_balance,
                leverage=leverage,
                risk_per_trade_pct=risk_per_trade_pct,
                max_trade_pct=max_trade_pct,
                position_multiplier=pos_mult,
            )
            pos_result = compute_position(pos_params)
            if pos_result.quantity <= 0:
                continue

            order_side = "BUY" if signal.side == TradeSide.LONG else "SELL"

            # Open position
            st.position = BacktestPosition(
                is_open=True,
                side=order_side,
                entry_price=signal.entry_price,
                quantity=pos_result.quantity,
                remaining_quantity=pos_result.quantity,
                stop_loss=adj_sl,
                take_profit_targets=tp_targets,
                tp_tiers_hit=[False] * len(tp_targets),
                opened_at=bar_ts_s,
                signal_type=signal.signal_type.value,
            )
            st.omega_history.clear()

        # Record equity
        equity_curve.append((bar_ts_s, balance))
        year_end_balance[year] = balance

        processed += 1
        if processed - last_log >= 100000:
            pct = processed / total_bars * 100
            logger.info("Progress: %d/%d (%.1f%%) balance=$%.2f trades=%d",
                        processed, total_bars, pct, balance, len(all_trades))
            last_log = processed

    # Close any remaining open positions at last bar price
    for sym in SYMBOLS:
        st = states[sym]
        if st.position.is_open and sym_bars.get(sym):
            last_bar = sym_bars[sym][-1]
            last_price = last_bar["close"]
            last_ts_s = last_bar["timestamp"] / 1000.0
            last_year = datetime.fromtimestamp(last_ts_s, tz=timezone.utc).year
            if st.position.side == "BUY":
                pnl = (last_price - st.position.entry_price) * st.position.remaining_quantity
            else:
                pnl = (st.position.entry_price - last_price) * st.position.remaining_quantity
            trade = BacktestTrade(
                symbol=sym, side=st.position.side,
                entry_price=st.position.entry_price, exit_price=last_price,
                quantity=st.position.quantity, pnl_usd=pnl + st.position.partial_pnl_accum,
                outcome="forced_close",
                opened_at=st.position.opened_at, closed_at=last_ts_s,
                signal_type=st.position.signal_type,
            )
            st.trades.append(trade)
            all_trades.append(trade)
            year_trades[last_year].append(trade)
            balance += pnl
            year_end_balance[last_year] = balance

    return {
        "initial_balance": initial_balance,
        "final_balance": balance,
        "all_trades": all_trades,
        "equity_curve": equity_curve,
        "year_start_balance": year_start_balance,
        "year_end_balance": year_end_balance,
        "year_trades": year_trades,
        "states": states,
    }


# ── Metrics computation ──────────────────────────────────────────────────

def compute_metrics(results: dict[str, Any]) -> str:
    """Compute and format all performance metrics."""
    initial = results["initial_balance"]
    final = results["final_balance"]
    trades = results["all_trades"]
    equity_curve = results["equity_curve"]
    year_start = results["year_start_balance"]
    year_end = results["year_end_balance"]
    year_trades = results["year_trades"]

    # Overall metrics
    total_return = (final - initial) / initial * 100
    total_pnl = final - initial
    years_sorted = sorted(year_start.keys())
    n_years = len(years_sorted)

    # CAGR (Compound Annual Growth Rate)
    # Use actual time span from equity curve, not calendar year count,
    # since data may span partial years (e.g. Mar 2022 – Mar 2026 = 4 years, not 5).
    if equity_curve and len(equity_curve) >= 2 and initial > 0 and final > 0:
        actual_years = (equity_curve[-1][0] - equity_curve[0][0]) / (365.25 * 24 * 3600)
        cagr = (final / initial) ** (1.0 / actual_years) - 1 if actual_years > 0 else 0.0
    else:
        cagr = 0.0

    # Win rate
    winning = [t for t in trades if t.pnl_usd > 0]
    losing = [t for t in trades if t.pnl_usd <= 0]
    win_rate = len(winning) / len(trades) * 100 if trades else 0.0

    # Max drawdown
    peak = initial
    max_dd = 0.0
    max_dd_pct = 0.0
    for ts, eq in equity_curve:
        if eq > peak:
            peak = eq
        dd = peak - eq
        dd_pct = dd / peak * 100 if peak > 0 else 0.0
        if dd_pct > max_dd_pct:
            max_dd_pct = dd_pct
            max_dd = dd

    # Max consecutive losses
    max_consec_loss = 0
    current_consec = 0
    sorted_trades = sorted(trades, key=lambda t: t.closed_at)
    for t in sorted_trades:
        if t.pnl_usd <= 0:
            current_consec += 1
            max_consec_loss = max(max_consec_loss, current_consec)
        else:
            current_consec = 0

    # Average win / loss
    avg_win = np.mean([t.pnl_usd for t in winning]) if winning else 0.0
    avg_loss = np.mean([t.pnl_usd for t in losing]) if losing else 0.0
    profit_factor = abs(sum(t.pnl_usd for t in winning)) / abs(sum(t.pnl_usd for t in losing)) if losing and sum(t.pnl_usd for t in losing) != 0 else float("inf")

    # Per-symbol breakdown
    sym_trades: dict[str, list[BacktestTrade]] = defaultdict(list)
    for t in trades:
        sym_trades[t.symbol].append(t)

    # Build report
    lines = []
    lines.append("=" * 70)
    lines.append("  6celue 回测报告 — 方案 v4 (6策略系统)")
    lines.append("=" * 70)
    lines.append("")
    lines.append(f"  初始本金:        ${initial:,.2f}")
    lines.append(f"  最终余额:        ${final:,.2f}")
    lines.append(f"  总收益:          ${total_pnl:,.2f} ({total_return:+.2f}%)")
    lines.append(f"  年化收益率(CAGR): {cagr*100:+.2f}%")
    lines.append(f"  杠杆:            {DEFAULT_LEVERAGE}x")
    lines.append(f"  回测年数:        {n_years}")
    lines.append("")
    lines.append("─" * 70)
    lines.append("  年度业绩 (复利)")
    lines.append("─" * 70)
    lines.append(f"  {'年份':<8} {'年初余额':>14} {'年末余额':>14} {'年收益':>12} {'收益率':>10} {'开单数':>8} {'胜率':>8}")
    lines.append("  " + "─" * 66)

    for yr in years_sorted:
        yr_start = year_start.get(yr, initial)
        yr_end_val = year_end.get(yr, yr_start)
        yr_pnl = yr_end_val - yr_start
        yr_ret = yr_pnl / yr_start * 100 if yr_start > 0 else 0.0
        yr_t = year_trades.get(yr, [])
        yr_wins = sum(1 for t in yr_t if t.pnl_usd > 0)
        yr_wr = yr_wins / len(yr_t) * 100 if yr_t else 0.0
        lines.append(
            f"  {yr:<8} ${yr_start:>12,.2f} ${yr_end_val:>12,.2f} "
            f"${yr_pnl:>10,.2f} {yr_ret:>+8.2f}% {len(yr_t):>7} {yr_wr:>6.1f}%"
        )

    lines.append("")
    lines.append("─" * 70)
    lines.append("  4年平均收益率")
    lines.append("─" * 70)
    yearly_returns = []
    for yr in years_sorted:
        yr_s = year_start.get(yr, initial)
        yr_e = year_end.get(yr, yr_s)
        yr_r = (yr_e - yr_s) / yr_s * 100 if yr_s > 0 else 0.0
        yearly_returns.append(yr_r)
    avg_annual = np.mean(yearly_returns) if yearly_returns else 0.0
    lines.append(f"  算术平均年收益率: {avg_annual:+.2f}%")
    lines.append(f"  复利年化(CAGR):   {cagr*100:+.2f}%")

    lines.append("")
    lines.append("─" * 70)
    lines.append("  交易统计")
    lines.append("─" * 70)
    lines.append(f"  总交易数:        {len(trades)}")
    lines.append(f"  盈利交易:        {len(winning)}")
    lines.append(f"  亏损交易:        {len(losing)}")
    lines.append(f"  胜率:            {win_rate:.1f}%")
    lines.append(f"  平均盈利:        ${avg_win:,.2f}")
    lines.append(f"  平均亏损:        ${avg_loss:,.2f}")
    lines.append(f"  盈亏比:          {profit_factor:.2f}")
    lines.append(f"  最大回撤:        ${max_dd:,.2f} ({max_dd_pct:.2f}%)")
    lines.append(f"  最大连亏:        {max_consec_loss} 单")

    lines.append("")
    lines.append("─" * 70)
    lines.append("  各币种明细")
    lines.append("─" * 70)
    lines.append(f"  {'币种':<10} {'交易数':>8} {'盈利':>8} {'亏损':>8} {'胜率':>8} {'总PnL':>12} {'平均PnL':>10}")
    lines.append("  " + "─" * 62)
    for sym in SYMBOLS:
        st = sym_trades.get(sym, [])
        if not st:
            lines.append(f"  {sym:<10} {'0':>8} {'0':>8} {'0':>8} {'N/A':>8} {'$0.00':>12} {'$0.00':>10}")
            continue
        sw = [t for t in st if t.pnl_usd > 0]
        sl = [t for t in st if t.pnl_usd <= 0]
        wr = len(sw) / len(st) * 100 if st else 0.0
        tp = sum(t.pnl_usd for t in st)
        ap = tp / len(st) if st else 0.0
        lines.append(
            f"  {sym:<10} {len(st):>8} {len(sw):>8} {len(sl):>8} "
            f"{wr:>6.1f}% ${tp:>10,.2f} ${ap:>8,.2f}"
        )

    lines.append("")
    lines.append("─" * 70)
    lines.append("  信号类型分布")
    lines.append("─" * 70)
    sig_types: dict[str, list[BacktestTrade]] = defaultdict(list)
    for t in trades:
        sig_types[t.signal_type].append(t)
    lines.append(f"  {'信号类型':<22} {'数量':>8} {'胜率':>8} {'总PnL':>12}")
    lines.append("  " + "─" * 50)
    for st_name, st_trades in sorted(sig_types.items()):
        sw = sum(1 for t in st_trades if t.pnl_usd > 0)
        wr = sw / len(st_trades) * 100 if st_trades else 0.0
        tp = sum(t.pnl_usd for t in st_trades)
        lines.append(f"  {st_name:<22} {len(st_trades):>8} {wr:>6.1f}% ${tp:>10,.2f}")

    lines.append("")
    lines.append("=" * 70)

    report = "\n".join(lines)
    return report


# ── Main ─────────────────────────────────────────────────────────────────

async def main() -> None:
    parser = argparse.ArgumentParser(description="6celue Backtest Engine")
    parser.add_argument("--initial-balance", type=float, default=10000.0)
    parser.add_argument("--years", type=int, default=4)
    parser.add_argument("--leverage", type=int, default=DEFAULT_LEVERAGE)
    args = parser.parse_args()

    # Calculate time range — data.binance.vision has data up to ~2 months ago
    # Use end of Feb 2026 as cutoff to ensure 4 full years of data
    end_dt = datetime(2026, 3, 1, tzinfo=timezone.utc)
    start_dt = end_dt - timedelta(days=args.years * 365)

    logger.info("=" * 60)
    logger.info("6celue Backtest Engine")
    logger.info("=" * 60)
    logger.info("Period: %s to %s", start_dt.strftime("%Y-%m-%d"), end_dt.strftime("%Y-%m-%d"))
    logger.info("Initial balance: $%.2f", args.initial_balance)
    logger.info("Leverage: %dx", args.leverage)
    logger.info("Symbols: %s", ", ".join(SYMBOLS))
    logger.info("")

    # Fetch historical data from data.binance.vision monthly archives
    logger.info("Fetching historical klines (this may take several minutes)...")
    all_bars = await fetch_all_symbols(SYMBOLS, start_dt, end_dt)

    total_bars = sum(len(v) for v in all_bars.values())
    logger.info("Total bars fetched: %d", total_bars)

    if total_bars == 0:
        logger.error("No data fetched! Check network connection.")
        return

    # Run backtest
    logger.info("")
    logger.info("Running backtest...")
    results = run_backtest(
        all_bars,
        initial_balance=args.initial_balance,
        leverage=args.leverage,
    )

    if not results:
        logger.error("Backtest failed!")
        return

    # Generate report
    report = compute_metrics(results)
    print("\n" + report)

    # Save report to file
    report_path = "backtest_report.txt"
    with open(report_path, "w", encoding="utf-8") as f:
        f.write(report)
    logger.info("\nReport saved to %s", report_path)


if __name__ == "__main__":
    asyncio.run(main())
