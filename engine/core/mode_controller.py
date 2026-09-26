"""Mode Controller - Manages system operating modes.

Three modes:
  NORMAL:  all strategies active, full execution
  PROTECT: reduced position size, relaxed DESE, conservative trailing
  FREEZE:  no new opens, only observation and exits

Transitions are driven by HealthReport scores.
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]

MODE_NORMAL = "NORMAL"
MODE_PROTECT = "PROTECT"
MODE_FREEZE = "FREEZE"

# Transition thresholds
NORMAL_TO_PROTECT = 70
PROTECT_TO_FREEZE = 50
FREEZE_TO_PROTECT = 60
PROTECT_TO_NORMAL = 85


class ModeController:
    """Manages system operating mode transitions."""

    def __init__(self, initial_mode: str = MODE_NORMAL):
        self.current_mode = initial_mode
        self.mode_history: list[dict[str, Any]] = []
        self.transition_count = 0

    def evaluate(self, health_score: float) -> str:
        """Evaluate and potentially transition mode based on health score.

        Returns:
            new_mode (may be same as current)
        """
        new_mode = self.current_mode

        if self.current_mode == MODE_NORMAL:
            if health_score < NORMAL_TO_PROTECT:
                new_mode = MODE_PROTECT

        elif self.current_mode == MODE_PROTECT:
            if health_score < PROTECT_TO_FREEZE:
                new_mode = MODE_FREEZE
            elif health_score >= PROTECT_TO_NORMAL:
                new_mode = MODE_NORMAL

        elif self.current_mode == MODE_FREEZE:
            if health_score >= FREEZE_TO_PROTECT:
                new_mode = MODE_PROTECT

        if new_mode != self.current_mode:
            self.transition_count += 1
            self.mode_history.append({
                "from": self.current_mode,
                "to": new_mode,
                "score": round(health_score, 1),
                "timestamp": datetime.now(timezone.utc).isoformat(),
            })
            self.current_mode = new_mode

        return self.current_mode

    def get_execution_params(self) -> dict[str, Any]:
        """Get execution parameters for current mode.

        These parameters modify how the execution engine behaves.
        """
        if self.current_mode == MODE_NORMAL:
            return {
                "mode": MODE_NORMAL,
                "position_size_mult": 1.0,
                "dese_sensitivity_mult": 1.0,
                "trailing_aggression": "NORMAL",
                "allow_new_opens": True,
                "max_positions": 6,
            }
        elif self.current_mode == MODE_PROTECT:
            return {
                "mode": MODE_PROTECT,
                "position_size_mult": 0.5,
                "dese_sensitivity_mult": 1.3,  # more sensitive (exit earlier)
                "trailing_aggression": "CONSERVATIVE",
                "allow_new_opens": True,
                "max_positions": 3,
            }
        else:  # FREEZE
            return {
                "mode": MODE_FREEZE,
                "position_size_mult": 0.0,
                "dese_sensitivity_mult": 1.0,
                "trailing_aggression": "NORMAL",
                "allow_new_opens": False,
                "max_positions": 0,
            }

    def summary(self) -> dict[str, Any]:
        return {
            "current_mode": self.current_mode,
            "transition_count": self.transition_count,
            "params": self.get_execution_params(),
            "history": self.mode_history[-10:],
        }

    def save(self, path: Path | None = None):
        if path is None:
            path = ROOT / "state_live" / "mode_state.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(self.summary(), indent=2) + "\n", encoding="utf-8")

    def load(self, path: Path | None = None):
        if path is None:
            path = ROOT / "state_live" / "mode_state.json"
        if not path.exists():
            return
        data = json.loads(path.read_text(encoding="utf-8"))
        self.current_mode = data.get("current_mode", MODE_NORMAL)
        self.transition_count = data.get("transition_count", 0)
        self.mode_history = data.get("history", [])
