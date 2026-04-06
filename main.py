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

from agent.trading_agent import AgentConfig, TradingAgent
from core.truth import DEFAULT_LEVERAGE, HEARTBEAT_INTERVAL_S
from dashboard.state import AgentSnapshot, StateWriter
from exchange.binance_client import BinanceClient
from exchange.binance_ws import MultiStreamManager
from risk.streak_cooldown import StreakStateManager
from strategies.base import BaseStrategy
from strategies.btc01_filter import Btc01FilterStrategy
from strategies.evolution_engine import EvolutionEngineStrategy
from strategies.interceptor import InterceptorStrategy
from strategies.omega_weights import OmegaWeightsStrategy
from strategies.pnl_manager import PnlManagerStrategy
from strategies.year1_opt_filter import Year1OptFilterStrategy
from utils.logger import setup_logging

logger = logging.getLogger(__name__)

# Default 6 symbols
DEFAULT_SYMBOLS = [
    "BTCUSDT",
    "ETHUSDT",
    "SOLUSDT",
    "BNBUSDT",
    "XRPUSDT",
    "DOGEUSDT",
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

    # Build agents (one per symbol)
    agents: dict[str, TradingAgent] = {}

    async with client:
        for sym in symbols:
            config = AgentConfig(
                symbol=sym,
                leverage=leverage,
                dry_run=dry_run,
            )
            strategies = build_strategies()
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

        # Set up WebSocket stream
        ws_manager = MultiStreamManager(
            symbols=symbols,
            interval="3m",
            testnet=testnet,
        )

        # Register callbacks
        for sym, agent in agents.items():
            ws_manager.register_callback(sym, agent.on_kline)

        # Start heartbeat task (also pushes state to dashboard)
        heartbeat_task = asyncio.create_task(
            _heartbeat_loop(agents, HEARTBEAT_INTERVAL_S, state_writer, dry_run)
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
) -> None:
    """Periodic heartbeat: log agent status and push to dashboard."""
    while True:
        await asyncio.sleep(interval)
        logger.info("-" * 40)
        logger.info("HEARTBEAT @ %s UTC", time.strftime("%H:%M:%S", time.gmtime()))
        for sym, agent in agents.items():
            status = agent.get_status()
            logger.info(
                "  [%s] ready=%s price=%.2f omega=%.4f signal=%s pos=%s pnl=%.2f",
                sym,
                status["ready"],
                status["price"],
                status["omega"],
                status["last_signal"],
                "OPEN" if status["position_open"] else "NONE",
                status["position_pnl"],
            )
            # Push snapshot to dashboard
            snap = AgentSnapshot(
                symbol=sym,
                ready=status["ready"],
                bar_count=status["bar_count"],
                price=status["price"],
                omega=status["omega"],
                position_open=status["position_open"],
                position_side=status["position_side"],
                position_pnl=status["position_pnl"],
                last_signal=status["last_signal"],
                timestamp=time.time(),
            )
            state_writer.update_agent(snap)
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
    args = parse_args()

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
