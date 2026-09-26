"""Recovery Engine — Auto-recover from degraded states.

Handles three recovery scenarios:
1. DEGRADE_MODE → reduce exposure, switch to shadow
2. STOP_ALL → close positions, pause trading
3. RECOVERY → gradually restore normal operation
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from enum import Enum


class SystemState(Enum):
    NORMAL = "NORMAL"
    WARNING = "WARNING"
    DEGRADED = "DEGRADED"
    STOPPED = "STOPPED"
    RECOVERING = "RECOVERING"


@dataclass
class RecoveryAction:
    action: str
    reason: str
    leverage_mult: float = 1.0
    size_mult: float = 1.0
    mode: str = "LIVE"


class RecoveryEngine:
    """Auto-recovery from degraded states."""

    def __init__(self):
        self.state = SystemState.NORMAL
        self.state_since = time.time()
        self.recovery_start = 0.0
        self.min_recovery_duration = 3600  # 1 hour minimum in recovery

    def evaluate(
        self,
        kill_switch_active: bool,
        drawdown: float,
        parity_gap: float,
        survival_mode: bool,
    ) -> RecoveryAction:
        """Evaluate current state and return recovery action."""

        # Kill switch → STOPPED
        if kill_switch_active:
            self.state = SystemState.STOPPED
            self.state_since = time.time()
            return RecoveryAction(
                action="STOP_ALL",
                reason="Kill switch active",
                leverage_mult=0.0,
                size_mult=0.0,
                mode="STOPPED",
            )

        # Deep drawdown → DEGRADED
        if drawdown < -0.20:
            self.state = SystemState.DEGRADED
            self.state_since = time.time()
            return RecoveryAction(
                action="REDUCE_EXPOSURE",
                reason=f"Deep drawdown: {drawdown:.1%}",
                leverage_mult=0.5,
                size_mult=0.3,
                mode="SHADOW",
            )

        # Moderate drawdown → WARNING
        if drawdown < -0.10:
            if self.state == SystemState.NORMAL:
                self.state = SystemState.WARNING
                self.state_since = time.time()
            return RecoveryAction(
                action="REDUCE_SIZE",
                reason=f"Moderate drawdown: {drawdown:.1%}",
                leverage_mult=0.7,
                size_mult=0.5,
            )

        # Large parity gap → WARNING
        if abs(parity_gap) > 0.10:
            self.state = SystemState.WARNING
            self.state_since = time.time()
            return RecoveryAction(
                action="REDUCE_SIZE",
                reason=f"Parity gap: {parity_gap:.1%}",
                leverage_mult=0.8,
                size_mult=0.7,
            )

        # Survival mode → WARNING
        if survival_mode:
            return RecoveryAction(
                action="HOLD",
                reason="Survival mode active",
                leverage_mult=0.5,
                size_mult=0.5,
            )

        # Recovery path
        if self.state in (SystemState.DEGRADED, SystemState.WARNING, SystemState.STOPPED):
            elapsed = time.time() - self.state_since
            if elapsed > self.min_recovery_duration:
                self.state = SystemState.RECOVERING
                self.recovery_start = time.time()
                return RecoveryAction(
                    action="GRADUAL_RESTORE",
                    reason=f"Recovering after {elapsed/3600:.1f}h",
                    leverage_mult=0.7,
                    size_mult=0.7,
                )

        if self.state == SystemState.RECOVERING:
            recovery_elapsed = time.time() - self.recovery_start
            if recovery_elapsed > 7200:  # 2 hours in recovery
                self.state = SystemState.NORMAL
                self.state_since = time.time()
                return RecoveryAction(
                    action="NORMAL",
                    reason="Recovery complete",
                    leverage_mult=1.0,
                    size_mult=1.0,
                )
            else:
                progress = recovery_elapsed / 7200
                return RecoveryAction(
                    action="GRADUAL_RESTORE",
                    reason=f"Recovery progress: {progress:.0%}",
                    leverage_mult=0.7 + 0.3 * progress,
                    size_mult=0.7 + 0.3 * progress,
                )

        # Normal state
        self.state = SystemState.NORMAL
        return RecoveryAction(
            action="NORMAL",
            reason="All clear",
            leverage_mult=1.0,
            size_mult=1.0,
        )

    @property
    def is_normal(self) -> bool:
        return self.state == SystemState.NORMAL

    @property
    def state_label(self) -> str:
        return self.state.value
