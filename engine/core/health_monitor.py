"""DMEO Health Monitor - System stability evaluation framework.

Monitors four risk domains:
1. Execution Risk (drift)
2. Model Drift Risk (cluster/DESE degradation)
3. Control Conflict Risk (DESE vs trailing)
4. Regime Shock Risk (market structure break)

Outputs a single Health Score (0-100) and triggers mode transitions.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]

# ─── Risk Weights ───
WEIGHT_EXECUTION = 0.30
WEIGHT_MODEL = 0.25
WEIGHT_CONTROL = 0.25
WEIGHT_REGIME = 0.20

# ─── Thresholds ───
EXECUTION_DRIFT_WARN = 0.02   # 2%
EXECUTION_DRIFT_FREEZE = 0.05 # 5%
CLUSTER_DRIFT_WARN = 0.15     # 15%
CLUSTER_DRIFT_FREEZE = 0.20   # 20%
CONFLICT_RATE_WARN = 0.08     # 8%
CONFLICT_RATE_FREEZE = 0.10   # 10%
REGIME_ENTROPY_MULTIPLIER = 2.0

# ─── Modes ───
MODE_NORMAL = "NORMAL"
MODE_PROTECT = "PROTECT"
MODE_FREEZE = "FREEZE"


class RiskDomain:
    """Single risk domain assessment."""

    def __init__(self, name: str, score: float = 100.0, status: str = "OK", details: dict | None = None):
        self.name = name
        self.score = max(0.0, min(100.0, score))
        self.status = status
        self.details = details or {}

    def to_dict(self) -> dict[str, Any]:
        return {
            "name": self.name,
            "score": round(self.score, 1),
            "status": self.status,
            "details": self.details,
        }


class HealthReport:
    """Complete system health report."""

    def __init__(self):
        self.execution = RiskDomain("Execution")
        self.model = RiskDomain("Model")
        self.control = RiskDomain("Control")
        self.regime = RiskDomain("Regime")
        self.timestamp = ""

    @property
    def total_score(self) -> float:
        return (
            self.execution.score * WEIGHT_EXECUTION
            + self.model.score * WEIGHT_MODEL
            + self.control.score * WEIGHT_CONTROL
            + self.regime.score * WEIGHT_REGIME
        )

    @property
    def mode(self) -> str:
        s = self.total_score
        if s >= 90:
            return MODE_NORMAL
        if s >= 70:
            return MODE_PROTECT
        if s >= 50:
            return MODE_PROTECT
        return MODE_FREEZE

    @property
    def status(self) -> str:
        s = self.total_score
        if s >= 90:
            return "Safe"
        if s >= 70:
            return "Watch"
        if s >= 50:
            return "Degraded"
        return "Dangerous"

    def to_dict(self) -> dict[str, Any]:
        return {
            "timestamp": self.timestamp,
            "total_score": round(self.total_score, 1),
            "mode": self.mode,
            "status": self.status,
            "domains": {
                "execution": self.execution.to_dict(),
                "model": self.model.to_dict(),
                "control": self.control.to_dict(),
                "regime": self.regime.to_dict(),
            },
        }

    def to_text(self) -> str:
        lines = []
        lines.append(f"DMEO Health Report [{self.timestamp}]")
        lines.append(f"{'='*50}")
        lines.append(f"Score: {self.total_score:.1f}/100 | Mode: {self.mode} | Status: {self.status}")
        lines.append(f"{'-'*50}")
        for d in [self.execution, self.model, self.control, self.regime]:
            bar = "#" * int(d.score / 5)
            lines.append(f"  {d.name:12s} {d.score:5.1f} {bar:20s} {d.status}")
        lines.append(f"{'='*50}")
        return "\n".join(lines)


def assess_execution_drift(
    drift_rate: float,
    parity_score: float,
    slippage_avg: float = 0.0,
) -> RiskDomain:
    """Assess execution risk from drift and parity metrics.

    Args:
        drift_rate: live vs backtest divergence (0-1)
        parity_score: parity test score (0-100)
        slippage_avg: average slippage (fraction of price)
    """
    score = 100.0
    status = "OK"
    details = {"drift_rate": drift_rate, "parity_score": parity_score, "slippage_avg": slippage_avg}

    if drift_rate >= EXECUTION_DRIFT_FREEZE:
        score = 30.0
        status = "CRITICAL"
    elif drift_rate >= EXECUTION_DRIFT_WARN:
        score = 70.0
        status = "WARNING"

    if parity_score < 95:
        score = min(score, 60.0)
        status = "DEGRADED"
    if parity_score < 90:
        score = min(score, 40.0)
        status = "CRITICAL"

    return RiskDomain("Execution", score, status, details)


def assess_model_drift(
    cluster_stability: float,
    dese_effectiveness: float,
    false_kill_rate: float,
) -> RiskDomain:
    """Assess model drift risk.

    Args:
        cluster_stability: 0-1 (1 = stable)
        dese_effectiveness: 0-1 (1 = effective)
        false_kill_rate: 0-1 (0 = no false kills)
    """
    score = 100.0
    status = "OK"

    # Cluster stability penalty
    if cluster_stability < 0.8:
        score -= (0.8 - cluster_stability) * 200

    # DESE effectiveness penalty
    if dese_effectiveness < 0.5:
        score -= (0.5 - dese_effectiveness) * 100

    # False kill penalty
    if false_kill_rate > 0.15:
        score -= (false_kill_rate - 0.15) * 300

    score = max(0.0, min(100.0, score))
    if score < 50:
        status = "CRITICAL"
    elif score < 70:
        status = "WARNING"

    return RiskDomain("Model", score, status, {
        "cluster_stability": cluster_stability,
        "dese_effectiveness": dese_effectiveness,
        "false_kill_rate": false_kill_rate,
    })


def assess_control_conflict(
    conflict_rate: float,
    dese_override_count: int,
    trailing_override_count: int,
    total_trades: int,
) -> RiskDomain:
    """Assess control conflict risk (DESE vs trailing fighting).

    Args:
        conflict_rate: (DESE triggers ∩ trailing overrides) / total trades
        dese_override_count: times DESE overrode trailing
        trailing_override_count: times trailing overrode DESE
        total_trades: total trades in window
    """
    score = 100.0
    status = "OK"

    if conflict_rate >= CONFLICT_RATE_FREEZE:
        score = 30.0
        status = "CRITICAL"
    elif conflict_rate >= CONFLICT_RATE_WARN:
        score = 65.0
        status = "WARNING"

    return RiskDomain("Control", score, status, {
        "conflict_rate": conflict_rate,
        "dese_overrides": dese_override_count,
        "trailing_overrides": trailing_override_count,
        "total_trades": total_trades,
    })


def assess_regime_shock(
    volatility_spike: float,
    correlation_breakdown: bool,
    regime_entropy: float,
    baseline_entropy: float = 1.0,
) -> RiskDomain:
    """Assess regime shock risk.

    Args:
        volatility_spike: current vol / baseline vol
        correlation_breakdown: True if cross-asset correlation collapsed
        regime_entropy: current regime entropy
        baseline_entropy: baseline regime entropy
    """
    score = 100.0
    status = "OK"

    # Volatility spike penalty
    if volatility_spike > 2.0:
        score -= (volatility_spike - 1.0) * 30

    # Correlation breakdown penalty
    if correlation_breakdown:
        score -= 30

    # Regime entropy penalty
    if baseline_entropy > 0:
        entropy_ratio = regime_entropy / baseline_entropy
        if entropy_ratio > REGIME_ENTROPY_MULTIPLIER:
            score -= (entropy_ratio - 1.0) * 20

    score = max(0.0, min(100.0, score))
    if score < 50:
        status = "CRITICAL"
    elif score < 70:
        status = "WARNING"

    return RiskDomain("Regime", score, status, {
        "volatility_spike": volatility_spike,
        "correlation_breakdown": correlation_breakdown,
        "regime_entropy": regime_entropy,
    })


def compute_health(
    execution_drift: float = 0.0,
    parity_score: float = 100.0,
    cluster_stability: float = 1.0,
    dese_effectiveness: float = 1.0,
    false_kill_rate: float = 0.0,
    conflict_rate: float = 0.0,
    dese_overrides: int = 0,
    trailing_overrides: int = 0,
    total_trades: int = 0,
    volatility_spike: float = 1.0,
    correlation_breakdown: bool = False,
    regime_entropy: float = 1.0,
) -> HealthReport:
    """Compute complete health report."""
    report = HealthReport()
    report.execution = assess_execution_drift(execution_drift, parity_score)
    report.model = assess_model_drift(cluster_stability, dese_effectiveness, false_kill_rate)
    report.control = assess_control_conflict(conflict_rate, dese_overrides, trailing_overrides, total_trades)
    report.regime = assess_regime_shock(volatility_spike, correlation_breakdown, regime_entropy)
    report.timestamp = datetime.now(timezone.utc).isoformat()
    return report


def save_health(report: HealthReport, path: Path | None = None):
    """Save health report to disk."""
    if path is None:
        path = ROOT / "state_live" / "health_report.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(report.to_dict(), indent=2) + "\n", encoding="utf-8")
