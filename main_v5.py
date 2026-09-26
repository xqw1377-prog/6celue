#!/usr/bin/env python3
"""V5 Trading System entry point (implementation in engine/live/)."""

from __future__ import annotations

import sys
from pathlib import Path

_ROOT = Path(__file__).resolve().parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from engine.live.agent import V5AgentState, V5TradingAgent
from engine.live.bootstrap import build_v5_trader
from engine.live.cli import main
from engine.live.constants import DEFAULT_SYMBOLS, ROOT
from engine.live.orchestrator import run_v5_trading_system

__all__ = [
    "DEFAULT_SYMBOLS",
    "ROOT",
    "V5AgentState",
    "V5TradingAgent",
    "build_v5_trader",
    "main",
    "run_v5_trading_system",
]

if __name__ == "__main__":
    main()
