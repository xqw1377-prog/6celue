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
    price_change_pct: float = 0.0  # 24h涨跌幅 (%)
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
class AccountBalance:
    """Binance account balance snapshot."""
    total_balance: float = 0.0       # Total wallet balance (USDT)
    available_balance: float = 0.0   # Available for new positions
    margin_used: float = 0.0        # Currently locked as margin
    unrealized_pnl: float = 0.0     # Total unrealized PnL from exchange
    margin_ratio: float = 0.0       # Margin ratio (0-1, >0.8 is dangerous)
    timestamp: float = 0.0


@dataclass
class FundAllocation:
    """Per-symbol capital allocation."""
    symbol: str = ""
    weight: float = 0.0              # 0-1, fraction of total capital
    allocated_usd: float = 0.0       # USD allocated to this symbol
    used_usd: float = 0.0           # USD currently in use (margin)
    available_usd: float = 0.0      # USD available for this symbol
    max_position_usd: float = 0.0   # Max notional position allowed


@dataclass
class FactorSuggestion:
    """A suggested parameter adjustment from daily review."""
    factor_name: str = ""           # e.g. "omega_threshold", "volume_shrink_ratio"
    current_value: float = 0.0
    suggested_value: float = 0.0
    reason: str = ""                # Why this change is suggested
    impact_estimate: str = ""       # Expected impact description
    confidence: float = 0.0         # 0-1 confidence in the suggestion


@dataclass
class CoinReviewStats:
    """Daily review statistics for a single coin."""
    symbol: str = ""
    trade_count: int = 0
    win_count: int = 0
    loss_count: int = 0
    win_rate: float = 0.0
    total_pnl: float = 0.0
    avg_win: float = 0.0
    avg_loss: float = 0.0
    profit_factor: float = 0.0
    signal_count: int = 0
    signal_hit_rate: float = 0.0    # Signals that led to trades / total signals
    avg_omega_at_entry: float = 0.0
    best_trade_pnl: float = 0.0
    worst_trade_pnl: float = 0.0
    avg_hold_time_min: float = 0.0


@dataclass
class DailyReview:
    """Daily review/backtesting report."""
    review_date: str = ""            # YYYY-MM-DD
    generated_at: float = 0.0
    coin_stats: list[CoinReviewStats] = field(default_factory=list)
    total_pnl: float = 0.0
    total_trades: int = 0
    overall_win_rate: float = 0.0
    suggestions: list[FactorSuggestion] = field(default_factory=list)
    applied: bool = False            # Whether suggestions have been applied
    applied_at: float = 0.0
    applied_by: str = ""            # "manual" or "auto"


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
    # New: account balance
    balance: AccountBalance = field(default_factory=AccountBalance)
    # New: fund allocation per symbol
    allocations: dict[str, FundAllocation] = field(default_factory=dict)
    allocation_mode: str = "equal"   # "equal", "weighted", "dynamic"
    # New: daily reviews
    reviews: list[DailyReview] = field(default_factory=list)
    pending_suggestions: list[FactorSuggestion] = field(default_factory=list)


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
        "balance": asdict(state.balance),
        "allocations": {k: asdict(v) for k, v in state.allocations.items()},
        "allocation_mode": state.allocation_mode,
        "reviews": [asdict(r) for r in state.reviews],
        "pending_suggestions": [asdict(s) for s in state.pending_suggestions],
    }


def _deserialize(data: dict[str, Any]) -> DashboardState:
    state = DashboardState()
    state.system_start_time = data.get("system_start_time", 0.0)
    state.last_update = data.get("last_update", 0.0)
    state.dry_run = data.get("dry_run", True)
    state.omega_history = data.get("omega_history", {})
    state.price_history = data.get("price_history", {})
    state.allocation_mode = data.get("allocation_mode", "equal")
    for k, v in data.get("agents", {}).items():
        state.agents[k] = AgentSnapshot(**v)
    for t in data.get("trades", []):
        state.trades.append(TradeRecord(**t))
    for s in data.get("signals", []):
        state.signals.append(SignalRecord(**s))
    bal = data.get("balance")
    if bal:
        state.balance = AccountBalance(**bal)
    for k, v in data.get("allocations", {}).items():
        state.allocations[k] = FundAllocation(**v)
    for r in data.get("reviews", []):
        coins = [CoinReviewStats(**c) for c in r.get("coin_stats", [])]
        sugs = [FactorSuggestion(**s) for s in r.get("suggestions", [])]
        review_data = {k: v for k, v in r.items() if k not in ("coin_stats", "suggestions")}
        state.reviews.append(DailyReview(**review_data, coin_stats=coins, suggestions=sugs))
    for ps in data.get("pending_suggestions", []):
        state.pending_suggestions.append(FactorSuggestion(**ps))
    return state
