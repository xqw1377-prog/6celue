#!/usr/bin/env python3
"""
6-Strategy Trading System — Main Orchestrator

Runs 6 independent trading agents (one per symbol), each executing
the full 6-strategy pipeline against Binance USDM Futures.

Strategies:
1. BTC01 Filter — UTC hour exclusion + asymmetric Omega thresholds
2. Year1 Optimization Filter — hour + day-of-week + Omega filter
3. Interceptor — triple-gate firewall (pressure/consistency/liquidity)
4. Omega Weights — multi-factor confidence scoring
5. Evolution Engine — self-healing drift detection
6. PnL Manager — position sizing + tiered take-profit

Usage:
    # Dry run (default, no real orders):
    python main.py

    # Live trading:
    python main.py --live

    # Custom symbols:
    python main.py --symbols BTCUSDT ETHUSDT SOLUSDT

    # With testnet:
    python main.py --testnet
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
from pathlib import Path
from typing import Any

from dotenv import load_dotenv

from agent.trading_agent import AgentConfig, TradingAgent
from core.health import HealthMonitor
from core.truth import DEFAULT_LEVERAGE, HEARTBEAT_INTERVAL_S
from dashboard.state import AccountBalance, AgentSnapshot, FundAllocation, StateWriter
from exchange.binance_client import BinanceClient
from exchange.binance_ws import MultiStreamManager
from risk.fund_allocator import AllocationConfig, FundAllocator
from risk.streak_cooldown import StreakStateManager
from strategies.base import BaseStrategy
from strategies.btc01_filter import Btc01FilterStrategy
from strategies.daily_review import DailyReviewEngine
from strategies.evolution_engine import EvolutionEngineStrategy
from strategies.interceptor import InterceptorStrategy
from strategies.omega_weights import OmegaWeightsStrategy
from strategies.pnl_manager import PnlManagerStrategy
from strategies.year1_opt_filter import Year1OptFilterStrategy
from utils.logger import setup_logging

logger = logging.getLogger(__name__)

# Default 12 symbols (V5 统一版本, 每币种独立配置)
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
CONFIG_PATH = ROOT / "config" / "settings.yaml"


def build_strategies() -> list[BaseStrategy]:
    """Build the 6 strategy instances."""
    return [
        Btc01FilterStrategy(),
        Year1OptFilterStrategy(),
        InterceptorStrategy(),
        OmegaWeightsStrategy(),
        EvolutionEngineStrategy(),
        PnlManagerStrategy(),
    ]


async def run_trading_system(
    symbols: list[str],
    api_key: str,
    api_secret: str,
    dry_run: bool = True,
    testnet: bool = False,
    leverage: int = DEFAULT_LEVERAGE,
) -> None:
    """
    Main trading loop: initialize agents, connect WebSocket, run forever.
    """
    logger.info("=" * 60)
    logger.info("6-STRATEGY TRADING SYSTEM")
    logger.info("=" * 60)
    logger.info("Symbols: %s", ", ".join(symbols))
    logger.info("Mode: %s", "DRY RUN" if dry_run else "LIVE TRADING")
    logger.info("Testnet: %s", testnet)
    logger.info("Leverage: %dx", leverage)
    logger.info("=" * 60)

    # Initialize Binance client
    client = BinanceClient(
        api_key=api_key,
        api_secret=api_secret,
        testnet=testnet,
    )

    # Initialize streak state manager
    streak_manager = StreakStateManager.load(STREAK_STATE_PATH)

    # Initialize dashboard state writer
    state_writer = StateWriter()

    # Initialize fund allocator
    alloc_config = AllocationConfig(
        mode="equal",
        leverage=leverage,
    )
    fund_allocator = FundAllocator(alloc_config, symbols)

    # Initialize daily review engine
    review_engine = DailyReviewEngine(symbols)

    # Build agents (one per symbol)
    agents: dict[str, TradingAgent] = {}

    async with client:
        # Set ISOLATED margin mode + leverage for all symbols (逐仓模式)
        if not dry_run:
            for sym in symbols:
                try:
                    await client.set_margin_type(sym, "ISOLATED")
                    logger.info("[%s] Margin type set to ISOLATED (逐仓)", sym)
                except Exception as e:
                    # -4046 = "No need to change margin type" (already ISOLATED)
                    err_msg = str(e)
                    logger.warning("[%s] set_margin_type: %s", sym, err_msg)
                try:
                    await client.set_leverage(sym, leverage)
                    logger.info("[%s] Leverage set to %dx", sym, leverage)
                except Exception as e:
                    logger.warning("[%s] set_leverage: %s", sym, e)

        for sym in symbols:
            config = AgentConfig(
                symbol=sym,
                leverage=leverage,
                dry_run=dry_run,
            )
            strategies = build_strategies()

            # Set realistic win-rate baseline for evolution engine.
            # Default 0.75 is too optimistic; backtest data shows ~45% WR.
            # Without this, the evolution engine falsely detects severe drift
            # after ~10 trades and starts rejecting valid signals.
            for strat in strategies:
                if isinstance(strat, EvolutionEngineStrategy):
                    strat.set_historical_baseline(sym, 0.45)

            agent = TradingAgent(
                config=config,
                strategies=strategies,
                binance_client=client,
                streak_manager=streak_manager,
            )
            agents[sym] = agent
            logger.info("[%s] Agent created with %d strategies", sym, len(strategies))

        # Initialize all agents (load historical data)
        init_tasks = [agent.initialize() for agent in agents.values()]
        await asyncio.gather(*init_tasks)
        logger.info("All %d agents initialized", len(agents))

        # ── 断网重连仓位同步回调 ──
        async def _on_ws_reconnect() -> None:
            """WebSocket重连后, 逐个Agent同步交易所实际持仓状态。"""
            logger.warning("=" * 40)
            logger.warning("WebSocket重连 — 开始12币种仓位同步")
            logger.warning("=" * 40)
            for sym, agent in agents.items():
                try:
                    await agent.sync_position_from_exchange()
                except Exception as e:
                    logger.error("[%s] 仓位同步异常: %s", sym, e)
            logger.warning("仓位同步完成")
            logger.warning("=" * 40)

        # Set up WebSocket stream
        ws_manager = MultiStreamManager(
            symbols=symbols,
            interval="3m",
            testnet=testnet,
            on_reconnect=_on_ws_reconnect,
        )

        # Register callbacks
        for sym, agent in agents.items():
            ws_manager.register_callback(sym, agent.on_kline)

        # Initialize health monitor (once, outside loop)
        health_monitor = HealthMonitor(symbols)
        health_monitor.set_ws_connected(True)

        # Start heartbeat task (once, outside loop)
        heartbeat_task = asyncio.create_task(
            _heartbeat_loop(
                agents, HEARTBEAT_INTERVAL_S, state_writer, dry_run,
                client, fund_allocator, review_engine, health_monitor,
            )
        )

        # Start WebSocket (runs forever)
        try:
            logger.info("Starting WebSocket stream for %d symbols...", len(symbols))
            await ws_manager.start()
        except asyncio.CancelledError:
            logger.info("Trading system shutting down...")
        finally:
            heartbeat_task.cancel()
            await ws_manager.stop()
            streak_manager.save()
            logger.info("Trading system stopped. Streak state saved.")


async def _heartbeat_loop(
    agents: dict[str, TradingAgent],
    interval: float,
    state_writer: StateWriter,
    dry_run: bool = True,
    client: BinanceClient | None = None,
    fund_allocator: FundAllocator | None = None,
    review_engine: DailyReviewEngine | None = None,
    health_monitor: HealthMonitor | None = None,
) -> None:
    """Periodic heartbeat: log agent status, sync balance, push to dashboard."""
    last_review_date = ""

    while True:
        await asyncio.sleep(interval)
        logger.info("-" * 40)
        logger.info("HEARTBEAT @ %s UTC", time.strftime("%H:%M:%S", time.gmtime()))

        # --- Sync Binance wallet balance ---
        if client and not dry_run:
            try:
                account_info = await client.get_account_info()
                state_writer._state.balance = AccountBalance(
                    total_balance=float(account_info.get("totalWalletBalance", 0)),
                    available_balance=float(account_info.get("availableBalance", 0)),
                    margin_used=float(account_info.get("totalInitialMargin", 0)),
                    unrealized_pnl=float(account_info.get("totalUnrealizedProfit", 0)),
                    margin_ratio=float(account_info.get("totalMaintMargin", 0)) / float(account_info.get("totalMarginBalance", 1) or 1),
                    timestamp=time.time(),
                )
                logger.info(
                    "  [Balance] total=$%.2f avail=$%.2f margin=$%.2f upnl=$%.2f",
                    state_writer._state.balance.total_balance,
                    state_writer._state.balance.available_balance,
                    state_writer._state.balance.margin_used,
                    state_writer._state.balance.unrealized_pnl,
                )
            except Exception as e:
                logger.error("  [Balance] Failed to sync: %s", e)
        elif dry_run:
            # Simulated balance for dry-run
            state_writer._state.balance = AccountBalance(
                total_balance=10000.0,
                available_balance=8500.0,
                margin_used=1200.0,
                unrealized_pnl=300.0,
                margin_ratio=0.12,
                timestamp=time.time(),
            )

        # --- Compute fund allocations ---
        if fund_allocator:
            total_bal = state_writer._state.balance.total_balance
            used_margins: dict[str, float] = {}
            for sym, agent in agents.items():
                if agent.position.is_open:
                    used_margins[sym] = (
                        agent.position.remaining_quantity * agent.position.entry_price
                        / agent._config.leverage
                    )
            allocations = fund_allocator.compute(total_bal, used_margins)
            for sym, alloc in allocations.items():
                state_writer._state.allocations[sym] = FundAllocation(
                    symbol=alloc.symbol,
                    weight=alloc.weight,
                    allocated_usd=alloc.allocated_usd,
                    used_usd=alloc.used_usd,
                    available_usd=alloc.available_usd,
                    max_position_usd=alloc.max_position_usd,
                )
            state_writer._state.allocation_mode = fund_allocator.mode

            # Push allocated balance to each agent for position sizing
            for sym, alloc in allocations.items():
                if sym in agents:
                    agents[sym]._config.allocated_balance = alloc.available_usd

        # --- Fetch 24h ticker data (涨跌幅) ---
        ticker_24h: dict[str, dict[str, float]] = {}
        if client:
            try:
                symbols_list = list(agents.keys())
                ticker_24h = await client.get_24hr_tickers(symbols_list)
                logger.info("  [Ticker] 24h涨跌幅已同步 (%d 币种)", len(ticker_24h))
            except Exception as e:
                logger.error("  [Ticker] 24h数据同步失败: %s", e)

        # Fallback: 如果REST API受限(地域限制等), 从K线历史估算24h涨跌幅
        if not ticker_24h:
            now_ts = time.time()
            for sym, agent in agents.items():
                hist = state_writer._state.price_history.get(sym, [])
                if len(hist) < 2:
                    continue
                current_price = agent.get_status().get("price", 0.0)
                if current_price <= 0:
                    continue
                # 在历史中找 ~24h 前的价格 (24h = 86400s)
                target_ts = now_ts - 86400
                best_price = hist[0][1]  # 最早的价格作为回退
                for ts, p in hist:
                    if ts <= target_ts:
                        best_price = p
                    else:
                        break
                if best_price > 0:
                    pct = (current_price - best_price) / best_price * 100
                    ticker_24h[sym] = {"change_pct": pct}
            if ticker_24h:
                logger.info("  [Ticker] 24h涨跌幅从K线历史估算 (%d 币种)", len(ticker_24h))

        # --- Agent snapshots ---
        for sym, agent in agents.items():
            status = agent.get_status()
            # 从24h ticker获取涨跌幅
            t24 = ticker_24h.get(sym, {})
            change_pct = t24.get("change_pct", 0.0)

            logger.info(
                "  [%s] ready=%s price=%.2f omega=%.4f signal=%s pos=%s pnl=%.2f 24h=%.2f%%",
                sym,
                status["ready"],
                status["price"],
                status["omega"],
                status["last_signal"],
                "OPEN" if status["position_open"] else "NONE",
                status["position_pnl"],
                change_pct,
            )
            snap = AgentSnapshot(
                symbol=sym,
                ready=status["ready"],
                bar_count=status["bar_count"],
                price=status["price"],
                omega=status["omega"],
                price_change_pct=change_pct,
                position_open=status["position_open"],
                position_side=status["position_side"],
                position_pnl=status["position_pnl"],
                last_signal=status["last_signal"],
                timestamp=time.time(),
            )
            state_writer.update_agent(snap)

        # --- Daily review (runs once per day at 00:05 UTC) ---
        if review_engine:
            from datetime import datetime, timezone
            now_utc = datetime.now(timezone.utc)
            today_str = now_utc.strftime("%Y-%m-%d")
            if now_utc.hour == 0 and now_utc.minute < 10 and today_str != last_review_date:
                try:
                    review = review_engine.generate_review(state_writer._state, today_str)
                    state_writer._state.reviews.append(review)
                    state_writer._state.pending_suggestions = list(review.suggestions)
                    # Keep last 30 reviews
                    if len(state_writer._state.reviews) > 30:
                        state_writer._state.reviews = state_writer._state.reviews[-30:]
                    last_review_date = today_str
                    logger.info("  [DailyReview] Generated review for %s", today_str)
                except Exception as e:
                    logger.error("  [DailyReview] Failed: %s", e)

        # --- Health check ---
        if health_monitor:
            for sym, agent in agents.items():
                health_monitor.record_heartbeat(sym)
                status = agent.get_status()
                if status.get("bar_count", 0) > 0:
                    health_monitor.record_kline(sym, time.time() * 1000)
            health = health_monitor.check()
            if health.stale_symbols:
                logger.warning(
                    "  [Health] %d symbols stale: %s",
                    len(health.stale_symbols),
                    ", ".join(health.stale_symbols),
                )
            health_monitor.flush()

        state_writer._state.dry_run = dry_run
        state_writer.flush()
        logger.info("-" * 40)


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="6-Strategy Binance Futures Trading System"
    )
    parser.add_argument(
        "--symbols",
        nargs="+",
        default=DEFAULT_SYMBOLS,
        help="Trading symbols (default: 12币种 V5策略)",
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
        default=os.environ.get("BINANCE_API_KEY", ""),
        help="Binance API key (or set BINANCE_API_KEY env var)",
    )
    parser.add_argument(
        "--api-secret",
        default=os.environ.get("BINANCE_API_SECRET", ""),
        help="Binance API secret (or set BINANCE_API_SECRET env var)",
    )
    return parser.parse_args()


def main() -> None:
    # Load .env file if it exists (for API keys etc.)
    env_path = Path(__file__).resolve().parent / ".env"
    if env_path.exists():
        load_dotenv(env_path)

    args = parse_args()

    # Read RISK_PCT and LEVERAGE from .env (config convergence)
    env_risk_pct = os.environ.get("RISK_PCT")
    env_leverage = os.environ.get("LEVERAGE")
    if env_leverage and not any("--leverage" in a for a in sys.argv):
        args.leverage = int(env_leverage)
    if env_risk_pct:
        # Store for agent config to use
        os.environ["RISK_PCT"] = str(env_risk_pct)

    # Setup logging
    setup_logging(level=args.log_level)

    # Validate API keys for live trading
    dry_run = not args.live
    if not dry_run and (not args.api_key or not args.api_secret):
        logger.error(
            "Live trading requires BINANCE_API_KEY and BINANCE_API_SECRET. "
            "Set them as environment variables or pass --api-key and --api-secret."
        )
        sys.exit(1)

    # Create data directory
    (ROOT / "data").mkdir(exist_ok=True)

    # Handle graceful shutdown
    loop = asyncio.new_event_loop()

    def shutdown_handler(sig: int, frame: Any) -> None:
        logger.info("Received signal %s, shutting down...", sig)
        for task in asyncio.all_tasks(loop):
            task.cancel()

    signal.signal(signal.SIGINT, shutdown_handler)
    signal.signal(signal.SIGTERM, shutdown_handler)

    # Run
    try:
        loop.run_until_complete(
            run_trading_system(
                symbols=args.symbols,
                api_key=args.api_key,
                api_secret=args.api_secret,
                dry_run=dry_run,
                testnet=args.testnet,
                leverage=args.leverage,
            )
        )
    except KeyboardInterrupt:
        logger.info("Keyboard interrupt, exiting...")
    finally:
        loop.close()


if __name__ == "__main__":
    main()
