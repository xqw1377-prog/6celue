"""
Shared state bridge between trading engine and dashboard.

The trading engine writes JSON state files; the dashboard reads them.
Thread-safe via atomic write (write-to-temp + rename).
"""

from __future__ import annotations

import json
import os
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any


STATE_DIR = Path("data/dashboard_state")


@dataclass
class TradeRecord:
    """A single completed trade."""
    signal_id: str = ""
    symbol: str = ""
    side: str = ""
    entry_price: float = 0.0
    exit_price: float = 0.0
    quantity: float = 0.0
    pnl_usd: float = 0.0
    outcome: str = ""  # "tp" or "sl"
    opened_at: float = 0.0
    closed_at: float = 0.0
    omega_at_entry: float = 0.0
    signal_type: str = ""


@dataclass
class SignalRecord:
    """A signal event (whether acted upon or rejected)."""
    timestamp: float = 0.0
    symbol: str = ""
    signal_type: str = ""
    side: str = ""
    omega: float = 0.0
    entry_price: float = 0.0
    action: str = ""  # "executed", "rejected", "cooldown"
    reject_reason: str = ""


@dataclass
class AgentSnapshot:
    """Point-in-time snapshot of one agent."""
    symbol: str = ""
    ready: bool = False
    bar_count: int = 0
    price: float = 0.0
    omega: float = 0.0
    kappa: float = 0.0
    entity: float = 0.0
    atr_14: float = 0.0
    volume: float = 0.0
    position_open: bool = False
    position_side: str = ""
    position_entry: float = 0.0
    position_qty: float = 0.0
    position_pnl: float = 0.0
    position_sl: float = 0.0
    last_signal: str = "NONE"
    cooldown_active: bool = False
    consecutive_sl: int = 0
    total_trades: int = 0
    winning_trades: int = 0
    timestamp: float = 0.0


@dataclass
class DashboardState:
    """Full dashboard state."""
    agents: dict[str, AgentSnapshot] = field(default_factory=dict)
    trades: list[TradeRecord] = field(default_factory=list)
    signals: list[SignalRecord] = field(default_factory=list)
    omega_history: dict[str, list[tuple[float, float]]] = field(default_factory=dict)
    price_history: dict[str, list[tuple[float, float]]] = field(default_factory=dict)
    system_start_time: float = 0.0
    last_update: float = 0.0
    dry_run: bool = True


class StateWriter:
    """Used by the trading engine to push state updates."""

    def __init__(self, state_dir: Path | str = STATE_DIR) -> None:
        self._dir = Path(state_dir)
        self._dir.mkdir(parents=True, exist_ok=True)
        self._state = DashboardState(system_start_time=time.time())
        self._max_history = 2000  # Max points per symbol in history

    def update_agent(self, snap: AgentSnapshot) -> None:
        self._state.agents[snap.symbol] = snap
        # Append to history
        ts = snap.timestamp or time.time()
        if snap.symbol not in self._state.omega_history:
            self._state.omega_history[snap.symbol] = []
            self._state.price_history[snap.symbol] = []
        self._state.omega_history[snap.symbol].append((ts, snap.omega))
        self._state.price_history[snap.symbol].append((ts, snap.price))
        # Trim history
        if len(self._state.omega_history[snap.symbol]) > self._max_history:
            self._state.omega_history[snap.symbol] = self._state.omega_history[snap.symbol][-self._max_history:]
            self._state.price_history[snap.symbol] = self._state.price_history[snap.symbol][-self._max_history:]

    def record_trade(self, trade: TradeRecord) -> None:
        self._state.trades.append(trade)
        # Keep last 500 trades
        if len(self._state.trades) > 500:
            self._state.trades = self._state.trades[-500:]

    def record_signal(self, signal: SignalRecord) -> None:
        self._state.signals.append(signal)
        if len(self._state.signals) > 1000:
            self._state.signals = self._state.signals[-1000:]

    def flush(self) -> None:
        """Atomic write of state to disk."""
        self._state.last_update = time.time()
        data = _serialize(self._state)
        path = self._dir / "state.json"
        tmp = self._dir / "state.json.tmp"
        with open(tmp, "w") as f:
            json.dump(data, f)
        os.replace(tmp, path)


class StateReader:
    """Used by the dashboard to read state."""

    def __init__(self, state_dir: Path | str = STATE_DIR) -> None:
        self._dir = Path(state_dir)

    def read(self) -> DashboardState | None:
        path = self._dir / "state.json"
        if not path.exists():
            return None
        try:
            with open(path) as f:
                data = json.load(f)
            return _deserialize(data)
        except (json.JSONDecodeError, KeyError):
            return None


def _serialize(state: DashboardState) -> dict[str, Any]:
    return {
        "agents": {k: asdict(v) for k, v in state.agents.items()},
        "trades": [asdict(t) for t in state.trades],
        "signals": [asdict(s) for s in state.signals],
        "omega_history": state.omega_history,
        "price_history": state.price_history,
        "system_start_time": state.system_start_time,
        "last_update": state.last_update,
        "dry_run": state.dry_run,
    }


def _deserialize(data: dict[str, Any]) -> DashboardState:
    state = DashboardState()
    state.system_start_time = data.get("system_start_time", 0.0)
    state.last_update = data.get("last_update", 0.0)
    state.dry_run = data.get("dry_run", True)
    state.omega_history = data.get("omega_history", {})
    state.price_history = data.get("price_history", {})
    for k, v in data.get("agents", {}).items():
        state.agents[k] = AgentSnapshot(**v)
    for t in data.get("trades", []):
        state.trades.append(TradeRecord(**t))
    for s in data.get("signals", []):
        state.signals.append(SignalRecord(**s))
    return state
