#!/usr/bin/env python3
"""
4-Year Backtester for the 6-Strategy Pipeline.

Fetches historical 3-minute klines from Binance public API,
feeds them through the physics engine + signal generation + full
6-strategy pipeline, simulates trades, and produces per-coin metrics.

Usage:
    python -m backtest.run_backtest
    python -m backtest.run_backtest --symbols ADAUSDT DOTUSDT
    python -m backtest.run_backtest --years 2
"""

from __future__ import annotations

import argparse
import asyncio
import copy
import csv
import json
import logging
import math
import os
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import aiohttp

# Add project root to path
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from core.logic_alignment import SignalResult, SignalType, TradeSide, compute_signal
from core.physics_engine import PhysicsEngine, PhysicsSnapshot
from core.truth import (
    ATR_MULTIPLIER,
    DEFAULT_LEVERAGE,
    OMEGA_COLLAPSE_THRESHOLD,
    OMEGA_COLLAPSE_WINDOW_MIN,
    OMEGA_VACUUM_THRESHOLD,
    TIER1_PNL_PCT,
    TIER1_REDUCE_PCT,
)
from strategies.base import BaseStrategy, StrategyVerdict, Verdict
from strategies.btc01_filter import Btc01FilterStrategy
from strategies.evolution_engine import EvolutionEngineStrategy
from strategies.interceptor import InterceptorStrategy
from strategies.omega_weights import OmegaWeightsStrategy
from strategies.pnl_manager import PnlManagerStrategy
from strategies.year1_opt_filter import Year1OptFilterStrategy

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger(__name__)

# ── Coins ───────────────────────────────────────────────────────────────────
NEW_4_COINS = ["ADAUSDT", "DOTUSDT", "LINKUSDT", "LTCUSDT"]
EXISTING_6_COINS = ["BTCUSDT", "ETHUSDT", "SOLUSDT", "BNBUSDT", "XRPUSDT", "DOGEUSDT"]
ALL_10_COINS = EXISTING_6_COINS + NEW_4_COINS

# ── Binance public kline endpoint (no auth, no geo-block) ────────────────────
# data-api.binance.vision is a public mirror that serves spot klines without
# geo-restrictions.  The OHLCV data is identical to the futures endpoint for
# the same symbols (the underlying candlestick structure is the same).
KLINE_URL = "https://data-api.binance.vision/api/v3/klines"
MAX_LIMIT = 1000  # Safe limit for this endpoint


# ── Data classes ────────────────────────────────────────────────────────────
@dataclass
class BacktestTrade:
    """A single simulated trade."""
    symbol: str = ""
    signal_type: str = ""
    side: str = ""
    entry_price: float = 0.0
    exit_price: float = 0.0
    stop_loss: float = 0.0
    quantity: float = 1.0
    remaining_quantity: float = 1.0
    pnl_usd: float = 0.0
    pnl_pct: float = 0.0
    entry_time: int = 0
    exit_time: int = 0
    outcome: str = ""  # tp, sl, omega_collapse
    hold_bars: int = 0
    omega_at_entry: float = 0.0
    take_profit_targets: list[float] = field(default_factory=list)
    tp_tiers_hit: list[bool] = field(default_factory=list)
    tier1_partial_closed: bool = False


@dataclass
class BacktestMetrics:
    """Aggregated metrics for one coin."""
    symbol: str = ""
    total_trades: int = 0
    winning_trades: int = 0
    losing_trades: int = 0
    win_rate: float = 0.0
    total_pnl_pct: float = 0.0
    avg_pnl_pct: float = 0.0
    avg_win_pct: float = 0.0
    avg_loss_pct: float = 0.0
    profit_factor: float = 0.0
    max_drawdown_pct: float = 0.0
    sharpe_ratio: float = 0.0
    avg_hold_bars: float = 0.0
    max_consecutive_loss: int = 0
    long_trades: int = 0
    short_trades: int = 0
    singularity_trades: int = 0
    grinder_trades: int = 0
    omega_collapse_exits: int = 0
    tier1_partial_closes: int = 0
    bars_processed: int = 0
    signals_generated: int = 0
    signals_rejected: int = 0
    data_start: str = ""
    data_end: str = ""


# ── Historical data fetcher ─────────────────────────────────────────────────
async def fetch_klines(
    session: aiohttp.ClientSession,
    symbol: str,
    interval: str = "3m",
    start_ms: int = 0,
    end_ms: int = 0,
) -> list[dict]:
    """Fetch klines from Binance public API in paginated chunks."""
    all_klines: list[dict] = []
    cursor = start_ms

    while cursor < end_ms:
        params = {
            "symbol": symbol,
            "interval": interval,
            "startTime": cursor,
            "endTime": end_ms,
            "limit": MAX_LIMIT,
        }
        for attempt in range(5):
            try:
                async with session.get(KLINE_URL, params=params, timeout=aiohttp.ClientTimeout(total=30)) as resp:
                    if resp.status == 429:
                        wait = int(resp.headers.get("Retry-After", "5"))
                        logger.warning("[%s] Rate limited, waiting %ds...", symbol, wait)
                        await asyncio.sleep(wait)
                        continue
                    if resp.status != 200:
                        text = await resp.text()
                        logger.error("[%s] HTTP %d: %s", symbol, resp.status, text[:200])
                        await asyncio.sleep(2)
                        continue
                    data = await resp.json()
                    break
            except (aiohttp.ClientError, asyncio.TimeoutError) as e:
                logger.warning("[%s] Request error (attempt %d): %s", symbol, attempt + 1, e)
                await asyncio.sleep(2 ** attempt)
        else:
            logger.error("[%s] Failed after 5 attempts at cursor=%d", symbol, cursor)
            break

        if not data:
            break

        for k in data:
            all_klines.append({
                "timestamp": int(k[0]),
                "open": float(k[1]),
                "high": float(k[2]),
                "low": float(k[3]),
                "close": float(k[4]),
                "volume": float(k[5]),
            })

        # Move cursor past last kline
        last_ts = int(data[-1][0])
        if last_ts <= cursor:
            break  # No progress
        cursor = last_ts + 1

        # Progress log every 50k bars
        if len(all_klines) % 50000 < MAX_LIMIT:
            logger.info(
                "  [%s] Fetched %d bars so far (%s)",
                symbol, len(all_klines),
                datetime.fromtimestamp(last_ts / 1000, tz=timezone.utc).strftime("%Y-%m-%d"),
            )

        # Rate limit: ~2 requests/sec to be safe
        await asyncio.sleep(0.5)

    logger.info("[%s] Total: %d bars fetched", symbol, len(all_klines))
    return all_klines


async def fetch_all_coins(
    symbols: list[str], years: int = 4
) -> dict[str, list[dict]]:
    """Fetch historical klines for all symbols."""
    now = datetime.now(timezone.utc)
    start = now - timedelta(days=years * 365)
    start_ms = int(start.timestamp() * 1000)
    end_ms = int(now.timestamp() * 1000)

    logger.info(
        "Fetching %d-year data for %d coins: %s -> %s",
        years, len(symbols),
        start.strftime("%Y-%m-%d"), now.strftime("%Y-%m-%d"),
    )

    result: dict[str, list[dict]] = {}
    # Cache directory
    cache_dir = ROOT / "data" / "backtest_cache"
    cache_dir.mkdir(parents=True, exist_ok=True)

    async with aiohttp.ClientSession() as session:
        for sym in symbols:
            cache_file = cache_dir / f"{sym}_{years}y_3m.json"
            if cache_file.exists():
                logger.info("[%s] Loading from cache: %s", sym, cache_file.name)
                klines = json.loads(cache_file.read_text())
                result[sym] = klines
                continue

            logger.info("[%s] Fetching from Binance...", sym)
            klines = await fetch_klines(session, sym, "3m", start_ms, end_ms)
            result[sym] = klines

            # Cache to disk
            if klines:
                cache_file.write_text(json.dumps(klines))
                logger.info("[%s] Cached %d bars to %s", sym, len(klines), cache_file.name)

    return result


# ── Backtester ──────────────────────────────────────────────────────────────
class SymbolBacktester:
    """Run the full 6-strategy pipeline on historical data for one symbol."""

    def __init__(self, symbol: str, leverage: int = DEFAULT_LEVERAGE) -> None:
        self.symbol = symbol
        self.leverage = leverage
        self.physics = PhysicsEngine()
        self.strategies: list[BaseStrategy] = [
            Btc01FilterStrategy(),
            Year1OptFilterStrategy(),
            InterceptorStrategy(),
            OmegaWeightsStrategy(),
            EvolutionEngineStrategy(),
            PnlManagerStrategy(),
        ]
        # Set a realistic historical baseline for evolution engine in backtest.
        # The default 0.75 is too optimistic for cold-start; use 0.45 which is
        # closer to typical strategy performance across market conditions.
        for s in self.strategies:
            if hasattr(s, "set_historical_baseline"):
                s.set_historical_baseline(symbol, 0.45)
        self.trades: list[BacktestTrade] = []
        self._current_trade: BacktestTrade | None = None
        self._omega_history: list[float] = []
        self._signal_count = 0
        self._reject_count = 0
        self._bars_processed = 0
        # Simulated capital per coin (equal split of $10000 across 6-10 coins)
        self._capital = 10000.0
        self._position_risk_pct = 0.015  # 1.5% risk per trade

    def run(self, klines: list[dict]) -> list[BacktestTrade]:
        """Process all klines sequentially."""
        logger.info("[%s] Running backtest on %d bars...", self.symbol, len(klines))

        for i, bar in enumerate(klines):
            self._bars_processed += 1
            snapshot = self.physics.update(bar)

            # Need minimum bars before trading (use total bars processed,
            # not physics.bar_count which is capped by rolling window size)
            if self._bars_processed < 500:
                continue

            # If in a position, monitor it
            if self._current_trade is not None:
                self._monitor_position(snapshot, bar)
                continue

            # Generate signal
            signal = compute_signal(snapshot)
            if not signal.is_actionable:
                continue

            self._signal_count += 1

            # Run strategy pipeline
            position_multiplier = 1.0
            adjusted_sl = signal.stop_loss
            tp_targets: list[float] = []
            rejected = False

            ctx = {"bar_timestamp": bar["timestamp"]}
            for strategy in self.strategies:
                verdict = strategy.evaluate(signal, snapshot, self.symbol, ctx)
                if verdict.verdict == Verdict.REJECT:
                    self._reject_count += 1
                    rejected = True
                    break
                position_multiplier *= verdict.position_multiplier
                if verdict.adjusted_stop_loss is not None:
                    adjusted_sl = verdict.adjusted_stop_loss
                if verdict.take_profit_targets:
                    tp_targets = verdict.take_profit_targets

            if rejected:
                continue

            # Execute simulated entry
            self._open_trade(signal, snapshot, bar, adjusted_sl, tp_targets, position_multiplier)

        # Close any remaining position at last bar's close
        if self._current_trade is not None and klines:
            self._close_trade(klines[-1]["close"], klines[-1]["timestamp"], "end_of_data")

        logger.info(
            "[%s] Backtest complete: %d trades, %d signals (%d rejected), %d bars",
            self.symbol, len(self.trades), self._signal_count,
            self._reject_count, self._bars_processed,
        )
        return self.trades

    def _open_trade(
        self,
        signal: SignalResult,
        snapshot: PhysicsSnapshot,
        bar: dict,
        stop_loss: float,
        tp_targets: list[float],
        multiplier: float,
    ) -> None:
        """Simulate opening a trade."""
        entry_price = signal.entry_price
        if entry_price <= 0 or stop_loss <= 0:
            return

        # Position sizing: risk-based
        risk_distance = abs(entry_price - stop_loss)
        if risk_distance <= 0:
            return

        risk_usd = self._capital * self._position_risk_pct * multiplier
        quantity = risk_usd / risk_distance
        # Cap at 25% of capital * leverage
        max_notional = self._capital * 0.25 * self.leverage
        if quantity * entry_price > max_notional:
            quantity = max_notional / entry_price

        side = "BUY" if signal.side == TradeSide.LONG else "SELL"

        self._current_trade = BacktestTrade(
            symbol=self.symbol,
            signal_type=signal.signal_type.value,
            side=side,
            entry_price=entry_price,
            stop_loss=stop_loss,
            quantity=quantity,
            remaining_quantity=quantity,
            entry_time=bar["timestamp"],
            omega_at_entry=snapshot.omega,
            take_profit_targets=tp_targets,
            tp_tiers_hit=[False] * len(tp_targets),
        )
        self._omega_history.clear()

    def _monitor_position(self, snapshot: PhysicsSnapshot, bar: dict) -> None:
        """Monitor an open position for exit conditions.
        
        Uses bar high/low for intrabar SL/TP detection (more realistic than close-only).
        """
        trade = self._current_trade
        if trade is None:
            return

        bar_high = bar["high"]
        bar_low = bar["low"]
        bar_close = snapshot.close

        # Track omega for collapse detection
        self._omega_history.append(snapshot.omega)
        if len(self._omega_history) > 20:
            self._omega_history = self._omega_history[-20:]

        trade.hold_bars += 1

        # ── Omega collapse emergency exit ──
        if self._detect_omega_collapse():
            self._close_trade(bar_close, bar["timestamp"], "omega_collapse")
            return

        # ── Stop-loss check (use bar low for LONG, bar high for SHORT) ──
        if trade.side == "BUY":
            if bar_low <= trade.stop_loss:
                self._close_trade(trade.stop_loss, bar["timestamp"], "sl")
                return
        else:
            if bar_high >= trade.stop_loss:
                self._close_trade(trade.stop_loss, bar["timestamp"], "sl")
                return

        # ── Tiered take-profit (use bar high for LONG, bar low for SHORT) ──
        for i, tp in enumerate(trade.take_profit_targets):
            if i >= len(trade.tp_tiers_hit) or trade.tp_tiers_hit[i]:
                continue

            tp_hit = False
            if trade.side == "BUY" and bar_high >= tp:
                tp_hit = True
            elif trade.side == "SELL" and bar_low <= tp:
                tp_hit = True

            if tp_hit:
                trade.tp_tiers_hit[i] = True
                if i == 0:
                    # Tier 1: reduce 30%, move SL to entry
                    reduce_qty = trade.quantity * TIER1_REDUCE_PCT
                    if reduce_qty > 0 and trade.remaining_quantity > reduce_qty:
                        # Calculate PnL for partial close at TP price
                        if trade.side == "BUY":
                            partial_pnl = (tp - trade.entry_price) * reduce_qty
                        else:
                            partial_pnl = (trade.entry_price - tp) * reduce_qty
                        trade.pnl_usd += partial_pnl
                        trade.remaining_quantity -= reduce_qty
                        trade.stop_loss = trade.entry_price  # Breakeven
                        trade.tier1_partial_closed = True
                else:
                    # Tier 2+: close all remaining at TP price
                    self._close_trade(tp, bar["timestamp"], "tp")
                    return

        # ── Max hold time (prevent stuck positions): 960 bars = ~48h ──
        if trade.hold_bars > 960:
            self._close_trade(bar_close, bar["timestamp"], "timeout")

    def _detect_omega_collapse(self) -> bool:
        if len(self._omega_history) < OMEGA_COLLAPSE_WINDOW_MIN:
            return False
        recent = self._omega_history[-OMEGA_COLLAPSE_WINDOW_MIN:]
        if len(recent) < 2:
            return False
        peak = max(recent[:-1])
        current = recent[-1]
        return peak >= OMEGA_VACUUM_THRESHOLD and current <= OMEGA_COLLAPSE_THRESHOLD

    def _close_trade(self, exit_price: float, exit_time: int, outcome: str) -> None:
        trade = self._current_trade
        if trade is None:
            return

        # Compute PnL on remaining quantity
        if trade.side == "BUY":
            remaining_pnl = (exit_price - trade.entry_price) * trade.remaining_quantity
        else:
            remaining_pnl = (trade.entry_price - exit_price) * trade.remaining_quantity
        trade.pnl_usd += remaining_pnl

        # PnL as percentage of risked capital
        notional = trade.quantity * trade.entry_price
        trade.pnl_pct = (trade.pnl_usd / notional * 100) if notional > 0 else 0.0

        trade.exit_price = exit_price
        trade.exit_time = exit_time
        trade.outcome = outcome

        self.trades.append(trade)
        self._current_trade = None
        self._omega_history.clear()

        # Record outcome for evolution engine
        # A trade is a "win" if it made money, regardless of exit reason
        is_win = trade.pnl_usd > 0
        for strategy in self.strategies:
            if hasattr(strategy, "record_outcome"):
                strategy.record_outcome(self.symbol, is_win)


# ── Metrics computation ─────────────────────────────────────────────────────
def compute_metrics(symbol: str, trades: list[BacktestTrade], bars_processed: int,
                    signal_count: int, reject_count: int,
                    data_start: str, data_end: str,
                    years: float = 4.0) -> BacktestMetrics:
    """Compute aggregated metrics from a list of trades."""
    m = BacktestMetrics(symbol=symbol)
    m.bars_processed = bars_processed
    m.signals_generated = signal_count
    m.signals_rejected = reject_count
    m.data_start = data_start
    m.data_end = data_end

    if not trades:
        return m

    m.total_trades = len(trades)
    wins = [t for t in trades if t.pnl_usd > 0]
    losses = [t for t in trades if t.pnl_usd <= 0]
    m.winning_trades = len(wins)
    m.losing_trades = len(losses)
    m.win_rate = m.winning_trades / m.total_trades if m.total_trades > 0 else 0.0

    pnl_pcts = [t.pnl_pct for t in trades]
    m.total_pnl_pct = sum(pnl_pcts)
    m.avg_pnl_pct = m.total_pnl_pct / m.total_trades if m.total_trades else 0.0
    m.avg_win_pct = sum(t.pnl_pct for t in wins) / len(wins) if wins else 0.0
    m.avg_loss_pct = sum(t.pnl_pct for t in losses) / len(losses) if losses else 0.0

    # Profit factor
    gross_profit = sum(t.pnl_usd for t in wins)
    gross_loss = abs(sum(t.pnl_usd for t in losses))
    m.profit_factor = gross_profit / gross_loss if gross_loss > 0 else float("inf")

    # Max drawdown (on cumulative PnL curve)
    cum_pnl = 0.0
    peak_pnl = 0.0
    max_dd = 0.0
    for t in trades:
        cum_pnl += t.pnl_pct
        peak_pnl = max(peak_pnl, cum_pnl)
        dd = peak_pnl - cum_pnl
        max_dd = max(max_dd, dd)
    m.max_drawdown_pct = max_dd

    # Sharpe ratio (annualized, assuming ~175,200 bars/year at 3min)
    if len(pnl_pcts) > 1:
        import numpy as np
        pnl_arr = np.array(pnl_pcts)
        mean_r = float(np.mean(pnl_arr))
        std_r = float(np.std(pnl_arr, ddof=1))
        if std_r > 0:
            # Annualize: sqrt(trades_per_year)
            trades_per_year = m.total_trades / years if m.total_trades > 0 else 1
            m.sharpe_ratio = (mean_r / std_r) * math.sqrt(trades_per_year)
        else:
            m.sharpe_ratio = 0.0

    # Average hold time
    m.avg_hold_bars = sum(t.hold_bars for t in trades) / m.total_trades

    # Max consecutive losses
    streak = 0
    max_streak = 0
    for t in trades:
        if t.pnl_usd <= 0:
            streak += 1
            max_streak = max(max_streak, streak)
        else:
            streak = 0
    m.max_consecutive_loss = max_streak

    # Trade type breakdown
    m.long_trades = sum(1 for t in trades if t.side == "BUY")
    m.short_trades = sum(1 for t in trades if t.side == "SELL")
    m.singularity_trades = sum(1 for t in trades if "SINGULARITY" in t.signal_type)
    m.grinder_trades = sum(1 for t in trades if "GRINDER" in t.signal_type)
    m.omega_collapse_exits = sum(1 for t in trades if t.outcome == "omega_collapse")
    m.tier1_partial_closes = sum(1 for t in trades if t.tier1_partial_closed)

    return m


# ── Report generation ───────────────────────────────────────────────────────
def generate_report(
    all_metrics: list[BacktestMetrics],
    output_dir: Path,
) -> str:
    """Generate comparison report as markdown."""
    output_dir.mkdir(parents=True, exist_ok=True)

    # Sort by total PnL
    sorted_metrics = sorted(all_metrics, key=lambda m: m.total_pnl_pct, reverse=True)

    lines: list[str] = []
    lines.append("# 4年回测对比报告 (V5 进化引擎 + 完整6策略管线)")
    lines.append("")
    if not sorted_metrics:
        lines.append("**无回测数据**")
        report_text = "\n".join(lines)
        (output_dir / "backtest_report.md").write_text(report_text)
        return report_text
    lines.append(f"**回测周期**: {sorted_metrics[0].data_start} → {sorted_metrics[0].data_end}")
    lines.append(f"**策略管线**: BTC01过滤 → Year1优化 → 冷核拦截器 → Omega权重 → 进化引擎V5 → PnL管理")
    lines.append(f"**杠杆**: {DEFAULT_LEVERAGE}x | **单笔风险**: 1.5% | **单笔上限**: 25%分配资金")
    lines.append("")

    # ── Summary table ──
    lines.append("## 总览对比表")
    lines.append("")
    lines.append("| 排名 | 币种 | 交易数 | 胜率 | 总PnL% | 平均PnL% | 盈亏比 | 利润因子 | 最大回撤% | Sharpe | 连亏 |")
    lines.append("|---:|------|------:|-----:|-------:|--------:|------:|--------:|--------:|------:|-----:|")

    for rank, m in enumerate(sorted_metrics, 1):
        coin_label = m.symbol.replace("USDT", "")
        group = "🆕" if m.symbol in NEW_4_COINS else "📊"
        lines.append(
            f"| {rank} | {group} **{coin_label}** "
            f"| {m.total_trades} "
            f"| {m.win_rate:.1%} "
            f"| {m.total_pnl_pct:+.2f}% "
            f"| {m.avg_pnl_pct:+.4f}% "
            f"| {abs(m.avg_win_pct / m.avg_loss_pct) if m.avg_loss_pct else 0:.2f} "
            f"| {m.profit_factor:.2f} "
            f"| {m.max_drawdown_pct:.2f}% "
            f"| {m.sharpe_ratio:.2f} "
            f"| {m.max_consecutive_loss} |"
        )

    lines.append("")
    lines.append("> 🆕 = 新增4币种 (ADA/DOT/LINK/LTC)  📊 = 现有6币种")
    lines.append("")

    # ── Group comparison ──
    new_coins = [m for m in sorted_metrics if m.symbol in NEW_4_COINS]
    old_coins = [m for m in sorted_metrics if m.symbol in EXISTING_6_COINS]

    def group_avg(coins: list[BacktestMetrics]) -> dict[str, float]:
        if not coins:
            return {}
        n = len(coins)
        return {
            "trades": sum(m.total_trades for m in coins) / n,
            "win_rate": sum(m.win_rate for m in coins) / n,
            "total_pnl": sum(m.total_pnl_pct for m in coins) / n,
            "profit_factor": sum(m.profit_factor for m in coins) / n,
            "max_dd": sum(m.max_drawdown_pct for m in coins) / n,
            "sharpe": sum(m.sharpe_ratio for m in coins) / n,
        }

    new_avg = group_avg(new_coins)
    old_avg = group_avg(old_coins)

    lines.append("## 分组对比 (平均值)")
    lines.append("")
    lines.append("| 组别 | 平均交易数 | 平均胜率 | 平均总PnL% | 平均利润因子 | 平均最大回撤% | 平均Sharpe |")
    lines.append("|------|--------:|-------:|----------:|----------:|----------:|--------:|")
    if new_avg:
        lines.append(
            f"| 🆕 新4币 (ADA/DOT/LINK/LTC) "
            f"| {new_avg['trades']:.0f} "
            f"| {new_avg['win_rate']:.1%} "
            f"| {new_avg['total_pnl']:+.2f}% "
            f"| {new_avg['profit_factor']:.2f} "
            f"| {new_avg['max_dd']:.2f}% "
            f"| {new_avg['sharpe']:.2f} |"
        )
    if old_avg:
        lines.append(
            f"| 📊 现有6币 (BTC/ETH/SOL/BNB/XRP/DOGE) "
            f"| {old_avg['trades']:.0f} "
            f"| {old_avg['win_rate']:.1%} "
            f"| {old_avg['total_pnl']:+.2f}% "
            f"| {old_avg['profit_factor']:.2f} "
            f"| {old_avg['max_dd']:.2f}% "
            f"| {old_avg['sharpe']:.2f} |"
        )
    lines.append("")

    # ── Per-coin detail ──
    lines.append("## 各币种详细指标")
    lines.append("")

    for m in sorted_metrics:
        coin = m.symbol.replace("USDT", "")
        group = "🆕" if m.symbol in NEW_4_COINS else "📊"
        lines.append(f"### {group} {coin}")
        lines.append("")
        lines.append(f"- **数据范围**: {m.data_start} → {m.data_end}")
        lines.append(f"- **K线数**: {m.bars_processed:,} bars")
        lines.append(f"- **信号生成**: {m.signals_generated} (被拒: {m.signals_rejected})")
        lines.append(f"- **交易数**: {m.total_trades} (多: {m.long_trades}, 空: {m.short_trades})")
        lines.append(f"- **信号类型**: SINGULARITY {m.singularity_trades} | GRINDER {m.grinder_trades}")
        lines.append(f"- **胜率**: {m.win_rate:.1%} ({m.winning_trades}W / {m.losing_trades}L)")
        lines.append(f"- **总PnL**: {m.total_pnl_pct:+.2f}%")
        lines.append(f"- **平均盈利**: {m.avg_win_pct:+.4f}% | **平均亏损**: {m.avg_loss_pct:+.4f}%")
        lines.append(f"- **盈亏比**: {abs(m.avg_win_pct / m.avg_loss_pct) if m.avg_loss_pct else 0:.2f}")
        lines.append(f"- **利润因子**: {m.profit_factor:.2f}")
        lines.append(f"- **最大回撤**: {m.max_drawdown_pct:.2f}%")
        lines.append(f"- **Sharpe**: {m.sharpe_ratio:.2f}")
        lines.append(f"- **平均持仓**: {m.avg_hold_bars:.0f} bars ({m.avg_hold_bars * 3 / 60:.1f}h)")
        lines.append(f"- **最大连亏**: {m.max_consecutive_loss}")
        lines.append(f"- **Omega溃散退出**: {m.omega_collapse_exits}")
        lines.append(f"- **Tier1减仓**: {m.tier1_partial_closes}")
        lines.append("")

    # ── V5 Evolution engine observations ──
    lines.append("## V5进化引擎观察")
    lines.append("")
    lines.append("进化引擎在回测过程中的行为：")
    lines.append("- **胜率漂移检测**: 当实时胜率偏离历史基线 >15%时，因子被降权")
    lines.append("- **严重漂移拒绝**: 偏离 >30% 时，直接拒绝信号")
    lines.append("- **稳定性alpha**: EMA追踪一致性分数，达到0.85时触发逻辑版本进化")
    lines.append("- **确定性溢价**: 当Omega > 3.5 且 alpha > 0.796 时，增加10%仓位")
    lines.append("")

    report_text = "\n".join(lines)

    # Write report
    report_path = output_dir / "backtest_report.md"
    report_path.write_text(report_text, encoding="utf-8")
    logger.info("Report written to %s", report_path)

    # Also write CSV
    csv_path = output_dir / "backtest_summary.csv"
    with open(csv_path, "w", newline="", encoding="utf-8") as f:
        writer = csv.writer(f)
        writer.writerow([
            "Symbol", "Group", "Trades", "WinRate", "TotalPnL%",
            "AvgPnL%", "AvgWin%", "AvgLoss%", "ProfitFactor",
            "MaxDrawdown%", "Sharpe", "MaxConsLoss", "AvgHoldBars",
            "Singularity", "Grinder", "OmegaCollapse", "Tier1Partial",
        ])
        for m in sorted_metrics:
            group = "NEW" if m.symbol in NEW_4_COINS else "EXISTING"
            writer.writerow([
                m.symbol, group, m.total_trades,
                f"{m.win_rate:.4f}", f"{m.total_pnl_pct:.4f}",
                f"{m.avg_pnl_pct:.4f}", f"{m.avg_win_pct:.4f}",
                f"{m.avg_loss_pct:.4f}", f"{m.profit_factor:.4f}",
                f"{m.max_drawdown_pct:.4f}", f"{m.sharpe_ratio:.4f}",
                m.max_consecutive_loss, f"{m.avg_hold_bars:.1f}",
                m.singularity_trades, m.grinder_trades,
                m.omega_collapse_exits, m.tier1_partial_closes,
            ])
    logger.info("CSV written to %s", csv_path)

    # Write per-coin trade logs
    for m in sorted_metrics:
        trades_path = output_dir / f"trades_{m.symbol}.csv"
        # Find trades for this symbol
        # (We'll need to pass trades separately)

    return report_text


def write_trade_logs(
    all_trades: dict[str, list[BacktestTrade]], output_dir: Path
) -> None:
    """Write per-coin trade CSVs."""
    for sym, trades in all_trades.items():
        path = output_dir / f"trades_{sym}.csv"
        with open(path, "w", newline="", encoding="utf-8") as f:
            writer = csv.writer(f)
            writer.writerow([
                "Symbol", "SignalType", "Side", "EntryPrice", "ExitPrice",
                "StopLoss", "PnL_USD", "PnL%", "Outcome", "HoldBars",
                "OmegaAtEntry", "Tier1Partial", "EntryTime", "ExitTime",
            ])
            for t in trades:
                entry_dt = datetime.fromtimestamp(t.entry_time / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M")
                exit_dt = datetime.fromtimestamp(t.exit_time / 1000, tz=timezone.utc).strftime("%Y-%m-%d %H:%M") if t.exit_time else ""
                writer.writerow([
                    t.symbol, t.signal_type, t.side,
                    f"{t.entry_price:.6f}", f"{t.exit_price:.6f}",
                    f"{t.stop_loss:.6f}", f"{t.pnl_usd:.4f}",
                    f"{t.pnl_pct:.4f}", t.outcome, t.hold_bars,
                    f"{t.omega_at_entry:.4f}", t.tier1_partial_closed,
                    entry_dt, exit_dt,
                ])
        logger.info("[%s] Trade log: %d trades written to %s", sym, len(trades), path.name)


# ── Main ────────────────────────────────────────────────────────────────────
async def run(symbols: list[str], years: int = 4) -> None:
    """Main backtest entry point."""
    output_dir = ROOT / "data" / "backtest_results"

    # 1. Fetch data
    all_klines = await fetch_all_coins(symbols, years=years)

    # 2. Run backtests
    all_trades: dict[str, list[BacktestTrade]] = {}
    all_metrics: list[BacktestMetrics] = []

    for sym in symbols:
        klines = all_klines.get(sym, [])
        if not klines:
            logger.warning("[%s] No data, skipping", sym)
            continue

        bt = SymbolBacktester(sym)
        trades = bt.run(klines)
        all_trades[sym] = trades

        data_start = datetime.fromtimestamp(klines[0]["timestamp"] / 1000, tz=timezone.utc).strftime("%Y-%m-%d")
        data_end = datetime.fromtimestamp(klines[-1]["timestamp"] / 1000, tz=timezone.utc).strftime("%Y-%m-%d")

        # Compute actual data span in years for accurate Sharpe annualization
        data_span_years = (klines[-1]["timestamp"] - klines[0]["timestamp"]) / (1000 * 86400 * 365.25)
        if data_span_years <= 0:
            data_span_years = float(years)

        metrics = compute_metrics(
            sym, trades, bt._bars_processed,
            bt._signal_count, bt._reject_count,
            data_start, data_end,
            years=data_span_years,
        )
        all_metrics.append(metrics)

    # 3. Generate report
    report = generate_report(all_metrics, output_dir)

    # 4. Write trade logs
    write_trade_logs(all_trades, output_dir)

    logger.info("=" * 60)
    logger.info("BACKTEST COMPLETE")
    logger.info("=" * 60)
    print("\n" + report)


def main() -> None:
    parser = argparse.ArgumentParser(description="4-Year Strategy Backtest")
    parser.add_argument(
        "--symbols", nargs="+", default=ALL_10_COINS,
        help="Symbols to backtest",
    )
    parser.add_argument(
        "--years", type=int, default=4,
        help="Number of years of data (default: 4)",
    )
    args = parser.parse_args()
    asyncio.run(run(args.symbols, args.years))


if __name__ == "__main__":
    main()
