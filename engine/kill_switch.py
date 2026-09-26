"""Kill Switch — Emergency halt for trading system.

Three triggers:
1. Drawdown exceeds threshold
2. Parity gap too large
3. Manual STOP.flag file

When triggered:
- Close all positions
- Stop new entries
- Log reason
- Wait for manual reset
"""
from __future__ import annotations

import os
import time
from dataclasses import dataclass
from pathlib import Path


@dataclass
class KillSwitchState:
    active: bool = False
    reason: str = ""
    triggered_at: float = 0.0
    trigger_count: int = 0


class KillSwitch:
    """Emergency halt mechanism."""

    def __init__(
        self,
        max_drawdown_pct: float = 0.25,
        max_parity_gap_pct: float = 0.15,
        stop_flag_path: str = "STOP.flag",
    ):
        self.max_drawdown = max_drawdown_pct
        self.max_parity_gap = max_parity_gap_pct
        self.stop_flag_path = Path(stop_flag_path)
        self.state = KillSwitchState()

    def check(
        self,
        current_drawdown: float = 0.0,
        parity_gap: float = 0.0,
    ) -> tuple[bool, str]:
        """Check if kill switch should activate.

        Returns (should_stop, reason).
        """
        # Check manual stop flag
        if self.stop_flag_path.exists():
            self.state.active = True
            self.state.reason = "MANUAL_STOP_FLAG"
            self.state.triggered_at = time.time()
            return True, "MANUAL_STOP_FLAG"

        # Check drawdown
        if current_drawdown < -self.max_drawdown:
            self.state.active = True
            self.state.reason = f"DRAWDOWN_EXCEEDED={current_drawdown:.1%}"
            self.state.triggered_at = time.time()
            self.state.trigger_count += 1
            return True, self.state.reason

        # Check parity gap
        if abs(parity_gap) > self.max_parity_gap:
            self.state.active = True
            self.state.reason = f"PARITY_GAP={parity_gap:.1%}"
            self.state.triggered_at = time.time()
            self.state.trigger_count += 1
            return True, self.state.reason

        return False, ""

    def reset(self) -> None:
        """Manual reset (only after investigation)."""
        self.state.active = False
        self.state.reason = ""
        if self.stop_flag_path.exists():
            self.stop_flag_path.unlink()

    @property
    def is_active(self) -> bool:
        return self.state.active
