"""Capital Failure Mode Simulator - Stress test the capital topology.

Simulates extreme scenarios to find system breaking points:
- All 5 core positions drawdown simultaneously
- Tactical slot extreme volatility
- Leverage chain amplification
- Correlation collapse
"""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

from engine.core.capital import (
    CapitalTopology, build_topology, allocate_position,
    release_position, check_constraints, CORE_SLOTS, TACTICAL_WEIGHT,
    CORE_WEIGHT, ACTIVE_RATIO, MAX_EXPOSURE_RATIO,
)


@dataclass
class StressScenario:
    """A stress test scenario."""

    name: str
    description: str
    core_drawdown_pct: float = 0.0      # % drawdown on core positions
    tactical_drawdown_pct: float = 0.0  # % drawdown on tactical
    volatility_spike: float = 1.0       # multiplier
    correlation: float = 0.0            # 0-1
    leverage_multiplier: float = 1.0    # leverage scaling


@dataclass
class StressResult:
    """Result of a stress test."""

    scenario: str
    wallet_survived: bool
    reserve_intact: bool
    max_drawdown_pct: float
    total_loss: float
    exposure_at_risk: float
    margin_calls: int
    details: dict[str, Any] = field(default_factory=dict)


def simulate_stress(
    wallet: float,
    positions: list[dict[str, Any]],
    scenario: StressScenario,
) -> StressResult:
    """Run a stress test on the capital topology.

    Args:
        wallet: total wallet balance
        positions: list of {symbol, leverage, book}
        scenario: stress scenario to simulate
    """
    topology = build_topology(wallet)

    # Allocate positions
    for pos in positions:
        allocate_position(topology, pos["symbol"], pos["leverage"], pos.get("book", "CORE"))

    # Apply stress
    total_loss = 0.0
    margin_calls = 0

    for slot in topology.slots:
        if not slot.active:
            continue

        if slot.book == "CORE":
            dd = scenario.core_drawdown_pct
        else:
            dd = scenario.tactical_drawdown_pct

        # Apply correlation amplification
        dd *= (1 + scenario.correlation * 0.5)

        # Apply volatility spike
        dd *= scenario.volatility_spike

        # Compute loss in USDT
        position_notional = topology.active_capital * slot.weight * slot.leverage
        loss = position_notional * dd
        total_loss += loss
        slot.pnl_r = -dd * slot.leverage / 100  # approximate R

        # Check margin call (loss > 80% of margin)
        margin = topology.active_capital * slot.weight
        if loss > margin * 0.8:
            margin_calls += 1

    # Check survival
    remaining = wallet - total_loss
    wallet_survived = remaining > 0
    reserve_intact = remaining > wallet * 0.3  # reserve still > 30%
    max_dd = total_loss / wallet if wallet > 0 else 0
    exposure_at_risk = topology.total_exposure

    return StressResult(
        scenario=scenario.name,
        wallet_survived=wallet_survived,
        reserve_intact=reserve_intact,
        max_drawdown_pct=round(max_dd * 100, 2),
        total_loss=round(total_loss, 2),
        exposure_at_risk=round(exposure_at_risk, 2),
        margin_calls=margin_calls,
        details={
            "remaining_wallet": round(remaining, 2),
            "positions_stressed": len([s for s in topology.slots if s.active]),
        },
    )


def run_standard_scenarios(wallet: float, avg_leverage: int = 20) -> list[StressResult]:
    """Run standard stress scenarios.

    Returns list of results for each scenario.
    """
    # Default 5+1 positions (tactical capped at 25x)
    positions = [
        {"symbol": f"COIN_{i}", "leverage": avg_leverage, "book": "CORE"}
        for i in range(1, CORE_SLOTS + 1)
    ]
    positions.append({"symbol": "TACTICAL_1", "leverage": min(40, 25), "book": "TACTICAL"})

    scenarios = [
        StressScenario(
            name="Mild Drawdown",
            description="5% drawdown across all positions",
            core_drawdown_pct=0.05,
            tactical_drawdown_pct=0.05,
        ),
        StressScenario(
            name="Moderate Drawdown",
            description="10% drawdown, moderate correlation",
            core_drawdown_pct=0.10,
            tactical_drawdown_pct=0.10,
            correlation=0.3,
        ),
        StressScenario(
            name="Severe Drawdown",
            description="15% drawdown, high correlation",
            core_drawdown_pct=0.15,
            tactical_drawdown_pct=0.15,
            correlation=0.6,
        ),
        StressScenario(
            name="Black Swan",
            description="25% drawdown, full correlation, volatility spike",
            core_drawdown_pct=0.25,
            tactical_drawdown_pct=0.30,
            correlation=0.9,
            volatility_spike=1.5,
        ),
        StressScenario(
            name="Tactical Explosion",
            description="Core stable, tactical 40% loss",
            core_drawdown_pct=0.02,
            tactical_drawdown_pct=0.40,
        ),
        StressScenario(
            name="Leverage Cascade",
            description="10% drawdown with 2x leverage stress",
            core_drawdown_pct=0.10,
            tactical_drawdown_pct=0.10,
            leverage_multiplier=2.0,
        ),
    ]

    results = []
    for scenario in scenarios:
        result = simulate_stress(wallet, positions, scenario)
        results.append(result)

    return results


def format_stress_report(results: list[StressResult], wallet: float) -> str:
    """Format stress test results as readable text."""
    lines = []
    lines.append(f"Capital Stress Test Report (Wallet: {wallet:.0f} USDT)")
    lines.append(f"{'='*70}")
    lines.append(f"{'Scenario':20s} {'Survived':>8s} {'Reserve':>8s} {'MaxDD':>8s} {'Loss':>10s} {'Calls':>6s}")
    lines.append("-" * 70)

    for r in results:
        surv = "YES" if r.wallet_survived else "NO"
        resv = "YES" if r.reserve_intact else "NO"
        lines.append(
            f"{r.scenario:20s} {surv:>8s} {resv:>8s} {r.max_drawdown_pct:>7.1f}% "
            f"{r.total_loss:>10.2f} {r.margin_calls:>6d}"
        )

    lines.append(f"{'='*70}")
    return "\n".join(lines)
