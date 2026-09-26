"""Field Shadow Mode — Parallel SPES v2 computation without affecting trading.

Runs alongside existing trader logic, logs divergence for analysis.
Used for Phase 1 migration: shadow only, no control.

Usage in trader.py:
    from engine.field.field_shadow import FieldShadow

    class V4LiveTrader:
        def __init__(self):
            self._field_shadow = FieldShadow(self.coin)

        def on_bar(self, bar):
            # ... existing logic ...
            self._field_shadow.update(
                ema50=self._ema_50,
                ema200=self._ema_200,
                ema200_slope_pct=self._ema200_slope_pct,
                adx=self._cur_adx,
                timestamp_ms=self._cur_ts_ms,
            )
"""
from __future__ import annotations

import json
import math
import os
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any, Optional

from engine.field.regime_field_engine import FieldState, RegimeFieldEngine, update_field_state
from engine.field.field_policy import evaluate_field_policy, FieldPolicyResult
from engine.field.field_exit import evaluate_field_exit, FieldExitResult
from engine.field.field_sizing import compute_field_size
from engine.field.field_explainer import explain_field, format_field_log, classify_field_state


@dataclass
class ShadowRecord:
    bar_idx: int
    timestamp_ms: int
    r: float
    v: float
    a: float
    regime_state: str
    entry_action: str
    exit_action: str
    size_mult: float
    reason: str
    # Trader's actual decision for comparison
    trader_action: str = ""
    divergence: bool = False


class FieldShadow:
    """Shadow mode: computes SPES v2 decisions without affecting trading."""

    def __init__(self, symbol: str, enable_logging: bool = False):
        self.symbol = str(symbol or "").upper()
        self.engine = RegimeFieldEngine()
        self.state = self.engine.get_state(self.symbol)
        self.records: list[ShadowRecord] = []
        self.enable_logging = enable_logging
        self._log_path: Optional[Path] = None

        if enable_logging:
            # Use absolute path based on engine location
            _root = Path(__file__).resolve().parents[2]
            _state_dir = os.environ.get("V5_STATE_DIR", "")
            if _state_dir and Path(_state_dir).is_absolute():
                log_dir = Path(_state_dir) / "field_shadow"
            else:
                log_dir = _root / (_state_dir or "state_live") / "field_shadow"
            log_dir.mkdir(parents=True, exist_ok=True)
            self._log_path = log_dir / f"{self.symbol.lower()}_shadow.jsonl"

    def update(
        self,
        *,
        ema50: float = 0.0,
        ema200: float = 0.0,
        ema200_slope_pct: float = 0.0,
        breadth_up_ratio: float = 0.0,
        momentum_dir: str = "",
        momentum_score: float = 0.0,
        adx: float = 0.0,
        timestamp_ms: int = 0,
        bar_idx: int = 0,
    ) -> FieldState:
        """Update field state with new bar data."""
        self.state = update_field_state(
            self.state,
            ema50=ema50,
            ema200=ema200,
            ema200_slope_pct=ema200_slope_pct,
            breadth_up_ratio=breadth_up_ratio,
            momentum_dir=momentum_dir,
            momentum_score=momentum_score,
            adx=adx,
            timestamp_ms=timestamp_ms,
        )
        return self.state

    def evaluate_entry(
        self,
        side: str,
        omega: float = 0.0,
        omega_low: float = 0.5,
        trend_alignment: str = "",
    ) -> FieldPolicyResult:
        """Evaluate entry policy using current field state."""
        return evaluate_field_policy(
            side=side,
            regime_score=self.state.r,
            regime_velocity=self.state.v,
            regime_acceleration=self.state.a,
            omega=omega,
            omega_low=omega_low,
            trend_alignment=trend_alignment,
        )

    def evaluate_exit(
        self,
        pnl_r: float = 0.0,
        side: str = "LONG",
    ) -> FieldExitResult:
        """Evaluate exit policy using current field state."""
        return evaluate_field_exit(
            r=self.state.r,
            v=self.state.v,
            a=self.state.a,
            pnl_r=pnl_r,
            side=side,
        )

    def compute_size(self, side: str = "LONG", base_size: float = 1.0) -> float:
        """Compute position size multiplier."""
        return compute_field_size(
            r=self.state.r,
            v=self.state.v,
            a=self.state.a,
            base_size=base_size,
            side=side,
        )

    def log_record(
        self,
        bar_idx: int = 0,
        trader_action: str = "",
        entry_result: Optional[FieldPolicyResult] = None,
        exit_result: Optional[FieldExitResult] = None,
    ):
        """Log a shadow record for analysis."""
        entry_action = entry_result.action if entry_result else "N/A"
        exit_action = exit_result.action if exit_result else "N/A"
        size_mult = self.compute_size() if entry_result else 0.0
        reason = entry_result.reason if entry_result else ""

        record = ShadowRecord(
            bar_idx=bar_idx,
            timestamp_ms=self.state.timestamp_ms,
            r=self.state.r,
            v=self.state.v,
            a=self.state.a,
            regime_state=classify_field_state(self.state.r, self.state.v, self.state.a),
            entry_action=entry_action,
            exit_action=exit_action,
            size_mult=size_mult,
            reason=reason,
            trader_action=trader_action,
            divergence=(entry_action != trader_action and trader_action != ""),
        )
        self.records.append(record)

        if self._log_path:
            try:
                with open(self._log_path, "a", encoding="utf-8") as f:
                    f.write(json.dumps(asdict(record), default=str) + "\n")
            except Exception:
                pass

    def get_stats(self) -> dict[str, Any]:
        """Get shadow mode statistics."""
        if not self.records:
            return {"count": 0}

        divergences = sum(1 for r in self.records if r.divergence)
        return {
            "count": len(self.records),
            "divergences": divergences,
            "divergence_rate": round(divergences / len(self.records), 4) if self.records else 0.0,
            "r_mean": round(sum(r.r for r in self.records) / len(self.records), 4),
            "v_mean": round(sum(r.v for r in self.records) / len(self.records), 4),
            "a_mean": round(sum(r.a for r in self.records) / len(self.records), 4),
        }
