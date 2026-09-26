"""Execution Engine - Deterministic replay core.

The execution engine NEVER learns or adapts. It strictly executes
the strategy_vN parameters and produces deterministic outputs.

Pipeline: market_data → state_machine → risk → dese → trailing → strategy → arbiter → order
"""
from __future__ import annotations

from typing import Any

from engine.core.state_machine import StateMachine, TradeState
from engine.core.parity_tester import DecisionSnapshot


class ExitSignal:
    """Potential exit signal from one of the engines."""

    def __init__(self, source: str, reason: str = "", severity: float = 0.0):
        self.source = source  # "RISK" | "DESE" | "TRAILING" | "STRATEGY"
        self.reason = reason
        self.severity = severity


class RiskEngine:
    """Hard safety checks: margin cap + ATR stop.

    Runs first in the pipeline - these are non-negotiable exits.
    """

    def __init__(self, atr_sl: float, margin_cap_pct: float = 0.35):
        self.atr_sl = atr_sl
        self.margin_cap_pct = margin_cap_pct

    def check(
        self,
        entry_price: float,
        current_price: float,
        atr_value: float,
        leverage: int,
        side: str,
        sd: float,
    ) -> ExitSignal | None:
        if entry_price <= 0 or sd <= 0:
            return None

        # ATR hard stop
        if side == "LONG":
            if current_price <= entry_price - sd:
                return ExitSignal("RISK", "ATR_STOP")
        else:
            if current_price >= entry_price + sd:
                return ExitSignal("RISK", "ATR_STOP")

        # Margin cap (leverage 1:1)
        if leverage > 0:
            cap_pct = leverage / 100.0
            if side == "LONG":
                loss_pct = (entry_price - current_price) / entry_price
            else:
                loss_pct = (current_price - entry_price) / entry_price
            if loss_pct >= cap_pct:
                return ExitSignal("RISK", f"MARGIN_CAP_{loss_pct:.1%}")

        return None


class DESEngine:
    """Path deviation exit engine.

    Compares actual price path against expected mean-reversion path.
    Only active in EARLY and TRENDING states.
    """

    def __init__(self, base_threshold: float = 0.2):
        self.base_threshold = base_threshold

    def check(
        self,
        entry_price: float,
        current_price: float,
        expected_return: float,
        atr_value: float,
        side: str,
        state: TradeState,
        best_r: float,
        trailing_active: bool,
    ) -> ExitSignal | None:
        if entry_price <= 0 or atr_value <= 0:
            return None

        # PROTECTED: DESE disabled
        if state == TradeState.PROTECTED:
            return None

        # Trailing already active: skip DESE
        if trailing_active:
            return None

        # Effective threshold based on state
        if state == TradeState.TRENDING:
            effective_thr = self.base_threshold * 1.2
        else:
            effective_thr = self.base_threshold

        # Trend protection: raise threshold when already profitable
        if best_r >= 1.5:
            effective_thr *= 1.3

        # Compute normalized deviation
        if side == "LONG":
            actual_return = (current_price - entry_price) / entry_price
        else:
            actual_return = (entry_price - current_price) / entry_price

        deviation = expected_return - actual_return
        atr_ratio = atr_value / entry_price
        if atr_ratio <= 0:
            return None

        norm_dev = deviation / atr_ratio

        if norm_dev >= effective_thr:
            return ExitSignal(
                "DESE",
                f"norm_dev={norm_dev:.3f}>={effective_thr:.3f}",
                severity=norm_dev,
            )

        return None


class TrailingEngine:
    """Trailing stop management.

    Only active in TRENDING and PROTECTED states.
    """

    def __init__(self, trail_step: float = 0.2):
        self.trail_step = trail_step

    def check(
        self,
        current_price: float,
        entry_price: float,
        best_r: float,
        sd: float,
        side: str,
        state: TradeState,
        stop_loss: float,
    ) -> ExitSignal | None:
        if sd <= 0:
            return None

        # EARLY: trailing OFF
        if state == TradeState.EARLY:
            return None

        # Check if price hit trailing stop
        if side == "LONG" and current_price <= stop_loss:
            pr = max(best_r - self.trail_step, 0.0) if best_r > 0 else -1.0
            return ExitSignal("TRAILING", f"stop_hit pr={pr:.3f}R", severity=abs(pr))
        if side == "SHORT" and current_price >= stop_loss:
            pr = max(best_r - self.trail_step, 0.0) if best_r > 0 else -1.0
            return ExitSignal("TRAILING", f"stop_hit pr={pr:.3f}R", severity=abs(pr))

        return None


class Arbiter:
    """Exit conflict resolver.

    Priority:
    1. RISK (margin cap / ATR stop) - always wins
    2. STRATEGY (max RR / timeout) - from strategy rules
    3. DESE (early state) - path deviation
    4. TRAILING (trending/protected) - profit management
    """

    def decide(
        self,
        risk: ExitSignal | None,
        dese: ExitSignal | None,
        trailing: ExitSignal | None,
        strategy: ExitSignal | None,
        state: TradeState,
    ) -> ExitSignal | None:
        # Priority 1: Risk always wins
        if risk:
            return risk

        # Priority 2: Strategy exits (max RR, timeout)
        if strategy:
            return strategy

        # Priority 3 & 4: State-dependent
        if state == TradeState.EARLY:
            return dese  # DESE dominates in early state

        if state == TradeState.TRENDING:
            # Both can trigger, take the one with higher severity
            signals = [s for s in [dese, trailing] if s is not None]
            if signals:
                return max(signals, key=lambda s: s.severity)
            return None

        if state == TradeState.PROTECTED:
            return trailing  # Trailing dominates in protected state

        return None


class ExecutionEngine:
    """Deterministic execution engine.

    Never learns. Never adapts. Only executes strategy_vN rules.
    """

    def __init__(
        self,
        symbol: str,
        dese_threshold: float = 0.2,
        atr_sl: float = 15.0,
        trail_step: float = 0.2,
        max_rr: float = 3.5,
        max_hold_bars: int = 960,
        leverage: int = 30,
        state1_threshold: float = 1.0,
        state2_threshold: float = 2.0,
    ):
        self.symbol = symbol
        self.max_rr = max_rr
        self.max_hold_bars = max_hold_bars

        self.state_machine = StateMachine(state1_threshold, state2_threshold)
        self.risk = RiskEngine(atr_sl)
        self.dese = DESEngine(dese_threshold)
        self.trailing = TrailingEngine(trail_step)
        self.arbiter = Arbiter()

    def check_exit(
        self,
        entry_price: float,
        current_price: float,
        atr_value: float,
        sd: float,
        side: str,
        best_r: float,
        stop_loss: float,
        hold_bars: int,
        expected_return: float,
        leverage: int = 30,
    ) -> tuple[str, DecisionSnapshot]:
        """Check all exit conditions and return the decision.

        Returns:
            (exit_reason, snapshot) - exit_reason is "" if no exit
        """
        # State
        state = self.state_machine.get_state(best_r)

        # Trailing active?
        trailing_active = self.state_machine.is_trailing_active(state)

        # Risk check
        risk_signal = self.risk.check(entry_price, current_price, atr_value, leverage, side, sd)

        # DESE check
        dese_signal = self.dese.check(
            entry_price, current_price, expected_return, atr_value,
            side, state, best_r, trailing_active,
        )

        # Trailing check
        trail_signal = self.trailing.check(
            current_price, entry_price, best_r, sd, side, state, stop_loss,
        )

        # Strategy check (max RR, timeout)
        strategy_signal = None
        if best_r >= self.max_rr:
            strategy_signal = ExitSignal("STRATEGY", f"MAX_RR={best_r:.2f}")
        elif hold_bars >= self.max_hold_bars:
            strategy_signal = ExitSignal("STRATEGY", f"TIMEOUT={hold_bars}")

        # Arbiter
        final = self.arbiter.decide(risk_signal, dese_signal, trail_signal, strategy_signal, state)

        # Build snapshot
        snapshot = DecisionSnapshot(
            symbol=self.symbol,
            state=state.value,
            dese_norm_dev=dese_signal.severity if dese_signal else 0.0,
            dese_threshold=self.dese.base_threshold,
            dese_triggered=dese_signal is not None,
            trailing_active=trailing_active,
            trailing_intensity=self.state_machine.get_trailing_intensity(state),
            best_r=best_r,
            final_exit=final.source if final else "",
            exit_reason=final.reason if final else "",
        )

        exit_reason = final.reason if final else ""
        return exit_reason, snapshot
