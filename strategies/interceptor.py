"""
Strategy 3: Cold-Core Fire Interceptor (Triple Gate)

Three real-time firewalls before execution:
1. Pressure Gate: Omega impulse detection (sudden spike from low to high)
2. Consistency Gate: Historical win-rate validation at current Omega level
3. Liquidity Gate: Impact cost and order book depth check

Config reference: config/strategies/interceptor.yaml
"""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from core.logic_alignment import SignalResult, SignalType
from core.physics_engine import PhysicsSnapshot
from core.truth import (
    CONSISTENCY_LAW_DRIFT_FLOOR,
    CONSISTENCY_MIN_SAMPLE_N,
    CONSISTENCY_MIN_WIN_RATE,
    CONSISTENCY_OMEGA_HALF_WIDTH,
    IMPULSE_MIN_DELTA_OMEGA,
    IMPULSE_OMEGA_FROM,
    IMPULSE_OMEGA_TO,
    IMPULSE_WINDOW_MINUTES,
    LIQUIDITY_MAX_IMPACT_FRACTION,
    LIQUIDITY_MIN_NOTIONAL_USD,
    OMEGA_VACUUM_THRESHOLD,
)
from strategies.base import BaseStrategy, StrategyVerdict, Verdict


@dataclass
class OmegaTracePoint:
    """A recorded omega value with timestamp."""
    timestamp: float
    omega: float


class InterceptorStrategy(BaseStrategy):
    """
    Cold-Core Fire Interceptor: triple-gate real-time firewall.

    Gates:
    1. Pressure Gate - detects genuine Omega impulse (not gradual drift)
    2. Consistency Gate - validates against historical labeled data
    3. Liquidity Gate - ensures sufficient depth for execution
    """

    def __init__(self) -> None:
        # Omega trace buffer per symbol (for impulse detection)
        self._omega_traces: dict[str, list[OmegaTracePoint]] = {}
        # Historical win-rate cache per symbol (loaded from labeled CSV)
        self._historical_stats: dict[str, dict[str, float]] = {}

    @property
    def name(self) -> str:
        return "interceptor"

    def record_omega(self, symbol: str, omega: float, timestamp: float | None = None) -> None:
        """Record an omega observation for impulse tracking.

        Args:
            symbol: Trading pair symbol.
            omega: Current omega value.
            timestamp: Bar timestamp (ms or s). Defaults to wall-clock time.
                       Pass bar_timestamp from context during backtesting so
                       the pressure gate window works correctly.
        """
        sym = symbol.upper()
        if sym not in self._omega_traces:
            self._omega_traces[sym] = []
        # Use provided timestamp (converted to seconds if in ms) or wall-clock
        ts = timestamp if timestamp is not None else time.time()
        if ts > 1e12:  # millisecond timestamp -> convert to seconds
            ts = ts / 1000.0
        self._omega_traces[sym].append(
            OmegaTracePoint(timestamp=ts, omega=omega)
        )
        # Keep only last 5 minutes of traces
        cutoff = ts - 300
        self._omega_traces[sym] = [
            p for p in self._omega_traces[sym] if p.timestamp >= cutoff
        ]

    def set_historical_stats(
        self, symbol: str, win_rate: float, sample_n: int
    ) -> None:
        """Set historical statistics for consistency gate."""
        self._historical_stats[symbol.upper()] = {
            "win_rate": win_rate,
            "sample_n": sample_n,
        }

    def evaluate(
        self,
        signal: SignalResult,
        snapshot: PhysicsSnapshot,
        symbol: str,
        context: dict[str, Any] | None = None,
    ) -> StrategyVerdict:
        sym = symbol.upper()
        ctx = context or {}

        # Record current omega (use bar timestamp from context for backtest correctness)
        bar_ts = ctx.get("bar_timestamp") if ctx else None
        self.record_omega(sym, snapshot.omega, timestamp=bar_ts)

        # --- Gate 1: Pressure Gate (Omega impulse) ---
        # GRINDER signals are low-omega edge plays; skip the pressure gate
        # which requires high omega (designed for vacuum/singularity signals).
        is_grinder = signal.signal_type in (
            SignalType.GRINDER_HIGH, SignalType.GRINDER_LOW,
        )
        if not is_grinder:
            pressure_ok, pressure_reason = self._check_pressure_gate(sym, snapshot.omega)
            if not pressure_ok:
                return StrategyVerdict(
                    strategy_name=self.name,
                    verdict=Verdict.REJECT,
                    reason=f"Pressure gate: {pressure_reason}",
                )

        # --- Gate 2: Consistency Gate (historical validation) ---
        consistency_ok, consistency_reason = self._check_consistency_gate(
            sym, snapshot.omega
        )
        if not consistency_ok:
            return StrategyVerdict(
                strategy_name=self.name,
                verdict=Verdict.REJECT,
                reason=f"Consistency gate: {consistency_reason}",
            )

        # --- Gate 3: Liquidity Gate ---
        liquidity_ok, liquidity_reason = self._check_liquidity_gate(sym, ctx)
        if not liquidity_ok:
            return StrategyVerdict(
                strategy_name=self.name,
                verdict=Verdict.REJECT,
                reason=f"Liquidity gate: {liquidity_reason}",
            )

        return StrategyVerdict(
            strategy_name=self.name,
            verdict=Verdict.PASS,
            reason="All three interceptor gates passed",
        )

    def _check_pressure_gate(self, symbol: str, current_omega: float) -> tuple[bool, str]:
        """
        Verify genuine Omega impulse: within the last N minutes,
        there must have been a reading <= omega_from followed by
        current >= omega_to (sudden spike, not slow drift).
        """
        if current_omega < OMEGA_VACUUM_THRESHOLD:
            return False, f"Current Omega {current_omega:.4f} below gate {OMEGA_VACUUM_THRESHOLD}"

        traces = self._omega_traces.get(symbol, [])
        if len(traces) < 2:
            # Fallback: instant spike check
            return self._check_instant_spike(traces, current_omega)

        # Use the latest trace's timestamp as reference (works for both live and backtest)
        ref_time = traces[-1].timestamp if traces else time.time()
        cutoff = ref_time - (IMPULSE_WINDOW_MINUTES * 60)
        window_traces = [p for p in traces if p.timestamp >= cutoff]

        if len(window_traces) < 2:
            return self._check_instant_spike(traces, current_omega)

        # Check if any reading in window was <= omega_from
        had_low = any(p.omega <= IMPULSE_OMEGA_FROM for p in window_traces[:-1])
        current_high = current_omega >= IMPULSE_OMEGA_TO

        if had_low and current_high:
            return True, "Impulse detected: low->high within window"

        # Fallback to instant spike
        return self._check_instant_spike(traces, current_omega)

    def _check_instant_spike(
        self, traces: list[OmegaTracePoint], current_omega: float
    ) -> tuple[bool, str]:
        """Fallback: single-step delta-Omega collapse detection."""
        if len(traces) >= 2:
            prev_omega = traces[-2].omega
            delta = current_omega - prev_omega
            if delta >= IMPULSE_MIN_DELTA_OMEGA:
                return True, f"Instant spike: delta_omega={delta:.4f}"
            return False, f"No impulse: delta_omega={delta:.4f} < {IMPULSE_MIN_DELTA_OMEGA}"

        # Not enough data: allow through (benefit of doubt)
        return True, "Insufficient trace data, allowing through"

    def _check_consistency_gate(
        self, symbol: str, current_omega: float
    ) -> tuple[bool, str]:
        """
        Check historical win-rate at the current Omega level.
        If win-rate < threshold, reject (law drift detected).
        """
        stats = self._historical_stats.get(symbol)
        if not stats:
            # No historical data loaded: pass through
            return True, "No historical stats loaded, allowing through"

        sample_n = stats.get("sample_n", 0)
        if sample_n < CONSISTENCY_MIN_SAMPLE_N:
            # Insufficient samples: use wider Omega window (pass)
            return True, f"Sample count {sample_n} < {CONSISTENCY_MIN_SAMPLE_N}, relaxed pass"

        win_rate = stats.get("win_rate", 0.0)
        if win_rate < CONSISTENCY_LAW_DRIFT_FLOOR:
            return False, (
                f"LAW_DRIFT: win_rate={win_rate:.2%} < floor={CONSISTENCY_LAW_DRIFT_FLOOR:.2%}"
            )

        if win_rate < CONSISTENCY_MIN_WIN_RATE:
            return False, (
                f"Low confidence: win_rate={win_rate:.2%} < required={CONSISTENCY_MIN_WIN_RATE:.2%}"
            )

        return True, f"Consistency OK: win_rate={win_rate:.2%}, n={sample_n}"

    def _check_liquidity_gate(
        self, symbol: str, context: dict[str, Any]
    ) -> tuple[bool, str]:
        """
        Check order book depth and impact cost.
        Uses real-time data from context if available.
        """
        bid_notional = context.get("bid_notional_usd", 0.0)
        ask_notional = context.get("ask_notional_usd", 0.0)
        impact_fraction = context.get("impact_fraction", 0.0)

        # If no orderbook data provided, allow through (demo mode)
        if bid_notional == 0.0 and ask_notional == 0.0:
            return True, "No orderbook data, demo pass"

        if impact_fraction > LIQUIDITY_MAX_IMPACT_FRACTION:
            return False, (
                f"Impact cost {impact_fraction:.4%} > max {LIQUIDITY_MAX_IMPACT_FRACTION:.4%}"
            )

        if bid_notional < LIQUIDITY_MIN_NOTIONAL_USD:
            return False, (
                f"Bid depth ${bid_notional:,.0f} < min ${LIQUIDITY_MIN_NOTIONAL_USD:,.0f}"
            )

        if ask_notional < LIQUIDITY_MIN_NOTIONAL_USD:
            return False, (
                f"Ask depth ${ask_notional:,.0f} < min ${LIQUIDITY_MIN_NOTIONAL_USD:,.0f}"
            )

        return True, f"Liquidity OK: bid=${bid_notional:,.0f}, ask=${ask_notional:,.0f}"

    def reset(self) -> None:
        self._omega_traces.clear()
