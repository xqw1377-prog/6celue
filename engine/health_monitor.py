"""System Health Monitor — Track system vitals.

Monitors:
1. PnL curve stability
2. Drawdown trajectory
3. Regime distribution
4. Capital concentration
5. Parity (backtest vs live)
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any


@dataclass
class HealthMetrics:
    timestamp: float = 0.0
    # Performance
    pnl_total: float = 0.0
    pnl_daily: float = 0.0
    drawdown_current: float = 0.0
    drawdown_max: float = 0.0
    win_rate: float = 0.0
    # Risk
    positions_open: int = 0
    margin_used_pct: float = 0.0
    leverage_avg: float = 0.0
    # Regime
    regime_distribution: dict[str, int] = field(default_factory=dict)
    # System
    uptime_hours: float = 0.0
    signals_processed: int = 0
    trades_executed: int = 0
    kill_switch_active: bool = False
    survival_mode: bool = False


class HealthMonitor:
    """Track and report system health."""

    def __init__(self, state_dir: Path | None = None):
        self.state_dir = state_dir or Path("state_live")
        self.metrics = HealthMetrics()
        self.history: list[HealthMetrics] = []
        self._start_time = time.time()

    def update(self, **kwargs) -> None:
        """Update metrics with new values."""
        for k, v in kwargs.items():
            if hasattr(self.metrics, k):
                setattr(self.metrics, k, v)
        self.metrics.timestamp = time.time()
        self.metrics.uptime_hours = (time.time() - self._start_time) / 3600

    def snapshot(self) -> HealthMetrics:
        """Get current metrics snapshot."""
        return self.metrics

    def evaluate(self) -> tuple[str, list[str]]:
        """Evaluate overall health status.

        Returns (status, warnings).
        """
        warnings = []
        status = "HEALTHY"

        # Check drawdown
        if self.metrics.drawdown_current < -0.15:
            warnings.append(f"High drawdown: {self.metrics.drawdown_current:.1%}")
            status = "WARNING"

        if self.metrics.drawdown_current < -0.25:
            status = "CRITICAL"

        # Check margin usage
        if self.metrics.margin_used_pct > 0.8:
            warnings.append(f"High margin usage: {self.metrics.margin_used_pct:.0%}")
            status = "WARNING"

        # Check kill switch
        if self.metrics.kill_switch_active:
            warnings.append("Kill switch ACTIVE")
            status = "CRITICAL"

        # Check survival mode
        if self.metrics.survival_mode:
            warnings.append("Survival mode ACTIVE")
            if status == "HEALTHY":
                status = "WARNING"

        return status, warnings

    def save(self) -> None:
        """Save metrics to file."""
        out_dir = self.state_dir / "health"
        out_dir.mkdir(parents=True, exist_ok=True)

        # Save current
        with open(out_dir / "current.json", "w") as f:
            json.dump(self.metrics.__dict__, f, indent=2, default=str)

        # Append to history
        self.history.append(HealthMetrics(**self.metrics.__dict__))
        if len(self.history) > 1000:
            self.history = self.history[-500:]

    def get_summary(self) -> dict[str, Any]:
        """Get health summary for dashboard."""
        status, warnings = self.evaluate()
        return {
            "status": status,
            "warnings": warnings,
            "uptime_hours": round(self.metrics.uptime_hours, 1),
            "pnl_total": round(self.metrics.pnl_total, 2),
            "drawdown": round(self.metrics.drawdown_current, 4),
            "positions": self.metrics.positions_open,
            "margin_pct": round(self.metrics.margin_used_pct, 2),
            "kill_switch": self.metrics.kill_switch_active,
            "survival_mode": self.metrics.survival_mode,
        }
