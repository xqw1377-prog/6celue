"""
Streak Cooldown (口径B): consecutive stop-loss cooldown period.

After N consecutive stop-losses, the agent pauses new entries for a
configurable number of 3-minute bars.

- BTC: 4 consecutive SL => 240 bars (~12h) cooldown
- ETH/SOL/others: 3 consecutive SL => 200 bars (~10h) cooldown
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from core.truth import BAR_SECONDS_3M, STREAK_COOLDOWN_BTC, STREAK_COOLDOWN_DEFAULT


def streak_params_for_symbol(symbol: str) -> tuple[int, int]:
    """Return (threshold, cooldown_bars) for the given symbol."""
    base = symbol.upper().replace("USDT", "")
    if base == "BTC":
        return STREAK_COOLDOWN_BTC
    return STREAK_COOLDOWN_DEFAULT


@dataclass
class SymbolStreakState:
    """Streak state for a single symbol."""
    consecutive_sl: int = 0
    cooldown_until_ts: float = 0.0
    last_outcome: str = ""
    last_outcome_ts: float = 0.0

    def to_dict(self) -> dict[str, Any]:
        return {
            "consecutive_sl": self.consecutive_sl,
            "cooldown_until_ts": self.cooldown_until_ts,
            "last_outcome": self.last_outcome,
            "last_outcome_ts": self.last_outcome_ts,
        }

    @classmethod
    def from_dict(cls, d: dict[str, Any]) -> SymbolStreakState:
        return cls(
            consecutive_sl=int(d.get("consecutive_sl", 0)),
            cooldown_until_ts=float(d.get("cooldown_until_ts", 0)),
            last_outcome=str(d.get("last_outcome", "")),
            last_outcome_ts=float(d.get("last_outcome_ts", 0)),
        )


@dataclass
class StreakStateManager:
    """
    Manages streak cooldown state for all symbols.
    Persists to JSON file for crash recovery.
    """
    states: dict[str, SymbolStreakState] = field(default_factory=dict)
    state_path: Path | None = None

    @classmethod
    def load(cls, path: Path) -> StreakStateManager:
        """Load streak state from file."""
        mgr = cls(state_path=path)
        if path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                for sym, s in data.get("symbols", {}).items():
                    mgr.states[sym.upper()] = SymbolStreakState.from_dict(s)
            except (json.JSONDecodeError, OSError):
                pass
        return mgr

    def save(self) -> None:
        """Persist streak state to file."""
        if not self.state_path:
            return
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        doc = {
            "updated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
            "symbols": {sym: s.to_dict() for sym, s in sorted(self.states.items())},
        }
        self.state_path.write_text(
            json.dumps(doc, ensure_ascii=False, indent=2), encoding="utf-8"
        )

    def get_state(self, symbol: str) -> SymbolStreakState:
        sym = symbol.upper()
        if sym not in self.states:
            self.states[sym] = SymbolStreakState()
        return self.states[sym]

    def can_enter(self, symbol: str) -> tuple[bool, str]:
        """
        Check if the symbol is allowed to enter a new trade.

        Returns:
            (allowed, reason)
        """
        sym = symbol.upper()
        state = self.get_state(sym)
        threshold, cooldown_bars = streak_params_for_symbol(sym)

        # Check cooldown timer
        if state.cooldown_until_ts > 0 and time.time() < state.cooldown_until_ts:
            remaining = state.cooldown_until_ts - time.time()
            return False, (
                f"Cooldown active: {remaining:.0f}s remaining "
                f"(streak={state.consecutive_sl}, threshold={threshold})"
            )

        # Clear expired cooldown
        if state.cooldown_until_ts > 0 and time.time() >= state.cooldown_until_ts:
            state.cooldown_until_ts = 0.0
            state.consecutive_sl = 0
            self.save()

        return True, "No cooldown"

    def record_outcome(self, symbol: str, outcome: str) -> None:
        """
        Record a trade outcome ('sl' for stop-loss, 'tp' for take-profit/win).

        If consecutive SL reaches threshold, starts cooldown.
        """
        sym = symbol.upper()
        state = self.get_state(sym)
        state.last_outcome = outcome
        state.last_outcome_ts = time.time()

        if outcome in ("sl", "omega_collapse"):
            # omega_collapse is an emergency exit under adverse conditions;
            # treat it the same as a stop-loss for streak tracking purposes.
            state.consecutive_sl += 1
            threshold, cooldown_bars = streak_params_for_symbol(sym)
            if state.consecutive_sl >= threshold:
                cooldown_seconds = cooldown_bars * BAR_SECONDS_3M
                state.cooldown_until_ts = time.time() + cooldown_seconds
        elif outcome in ("tp", "breakeven"):
            # A breakeven SL after Tier 1 partial profit is net-profitable;
            # reset the streak counter just like a take-profit.
            state.consecutive_sl = 0
            state.cooldown_until_ts = 0.0

        self.save()
