"""Stability Hardening Layer — 防止系统发散。

四个核心护栏：
1. StrategyFreezeGuard: 策略变化 ≤ 5%/day
2. CapitalConcentrationGuard: 单币暴露 ≤ 25%
3. DriftHardGuard: 回测 vs 实盘偏差过大 → 冻结
4. RegimeStabilityLock: regime 高频翻转 → 锁定 RANGE
"""
from __future__ import annotations

import math
import time
from dataclasses import dataclass, field
from typing import Any


def _safe(v: float, default: float = 0.0) -> float:
    if v is None or (isinstance(v, float) and (math.isnan(v) or math.isinf(v))):
        return default
    return float(v)


# ── 1. Strategy Freeze Guard ─────────────────────────────────────

@dataclass
class FreezeGuard:
    """Prevent strategy parameter drift beyond daily limit."""
    max_daily_change_pct: float = 0.05  # 5%
    _last_values: dict[str, float] = field(default_factory=dict)
    _last_check_ts: float = 0.0

    def check(self, symbol: str, param: str, new_value: float) -> tuple[bool, str]:
        """Check if parameter change is within daily limit.

        Returns (allowed, reason).
        """
        key = f"{symbol}:{param}"
        old_value = self._last_values.get(key)

        if old_value is None:
            self._last_values[key] = new_value
            return True, "first_value"

        if old_value == 0:
            self._last_values[key] = new_value
            return True, "zero_base"

        delta_pct = abs(new_value - old_value) / abs(old_value)
        if delta_pct > self.max_daily_change_pct:
            return False, f"FreezeGuard_{param}_delta={delta_pct:.1%}>limit={self.max_daily_change_pct:.0%}"

        self._last_values[key] = new_value
        return True, "within_limit"

    def reset_daily(self) -> None:
        """Reset at midnight (call once per day)."""
        self._last_values.clear()


# ── 2. Capital Concentration Guard ────────────────────────────────

@dataclass
class ConcentrationGuard:
    """Prevent capital over-concentration in single symbol/regime."""
    max_weight: float = 0.25  # 25% max per symbol
    max_regime_weight: float = 0.60  # 60% max per regime type

    def check_allocations(self, allocations: dict[str, float]) -> tuple[dict[str, float], list[str]]:
        """Check and fix concentration violations.

        Returns (fixed_allocations, warnings).
        """
        warnings = []
        fixed = dict(allocations)

        # Check per-symbol concentration
        for sym, weight in fixed.items():
            if weight > self.max_weight:
                excess = weight - self.max_weight
                fixed[sym] = self.max_weight
                warnings.append(f"ConcentrationGuard_{sym}_clipped_{weight:.2%}_to_{self.max_weight:.0%}")

        # Re-normalize if clipped
        total = sum(fixed.values())
        if total > 0 and abs(total - 1.0) > 0.01:
            scale = 1.0 / total
            fixed = {k: v * scale for k, v in fixed.items()}

        return fixed, warnings


# ── 3. Live Drift Hard Constraint ─────────────────────────────────

@dataclass
class DriftHardGuard:
    """Freeze system if backtest vs live metrics diverge too much."""
    max_pnl_gap_pct: float = 0.15  # 15% PnL deviation
    max_wr_gap_pct: float = 0.10   # 10% WR deviation
    _backtest_metrics: dict[str, float] = field(default_factory=dict)
    _live_metrics: dict[str, float] = field(default_factory=dict)
    _frozen: bool = False
    _freeze_reason: str = ""

    def set_backtest(self, pnl_r: float, wr: float) -> None:
        self._backtest_metrics = {"pnl": pnl_r, "wr": wr}

    def update_live(self, pnl_r: float, wr: float) -> None:
        self._live_metrics = {"pnl": pnl_r, "wr": wr}

    def check(self) -> tuple[bool, str]:
        """Check if drift is within limits.

        Returns (ok, reason). If not ok, system should freeze.
        """
        if not self._backtest_metrics or not self._live_metrics:
            return True, "no_comparison_data"

        bt_pnl = self._backtest_metrics.get("pnl", 0)
        live_pnl = self._live_metrics.get("pnl", 0)
        bt_wr = self._backtest_metrics.get("wr", 0)
        live_wr = self._live_metrics.get("wr", 0)

        if bt_pnl != 0:
            pnl_gap = abs(live_pnl - bt_pnl) / abs(bt_pnl)
        else:
            pnl_gap = abs(live_pnl - bt_pnl)

        wr_gap = abs(live_wr - bt_wr)

        if pnl_gap > self.max_pnl_gap_pct:
            self._frozen = True
            self._freeze_reason = f"DriftHardGuard_PnL_gap={pnl_gap:.1%}>limit={self.max_pnl_gap_pct:.0%}"
            return False, self._freeze_reason

        if wr_gap > self.max_wr_gap_pct:
            self._frozen = True
            self._freeze_reason = f"DriftHardGuard_WR_gap={wr_gap:.1%}>limit={self.max_wr_gap_pct:.0%}"
            return False, self._freeze_reason

        return True, "within_limits"

    @property
    def is_frozen(self) -> bool:
        return self._frozen


# ── 4. Regime Stability Lock ──────────────────────────────────────

@dataclass
class RegimeStabilityLock:
    """Lock regime to RANGE if it oscillates too frequently."""
    lock_window: int = 50  # bars
    max_flips: int = 5     # max regime changes in window
    _regime_history: list[str] = field(default_factory=list)
    _locked: bool = False
    _lock_until_bar: int = 0

    def update(self, regime: str, bar_idx: int) -> str:
        """Update regime history and check for oscillation.

        Returns effective regime (locked to RANGE if oscillating).
        """
        self._regime_history.append(regime)
        if len(self._regime_history) > self.lock_window:
            self._regime_history = self._regime_history[-self.lock_window:]

        # Check if locked
        if self._locked and bar_idx < self._lock_until_bar:
            return "RANGE"
        elif self._locked and bar_idx >= self._lock_until_bar:
            self._locked = False

        # Count flips
        if len(self._regime_history) >= 3:
            flips = sum(
                1 for i in range(2, len(self._regime_history))
                if self._regime_history[i] != self._regime_history[i-1]
            )
            if flips >= self.max_flips:
                self._locked = True
                self._lock_until_bar = bar_idx + self.lock_window
                return "RANGE"

        return regime


# ── 5. Extreme Market Circuit Breaker ─────────────────────────────

@dataclass
class CircuitBreaker:
    """Halt trading during extreme market conditions."""
    max_price_change_pct: float = 0.10  # 10% price swing
    max_volume_spike: float = 5.0       # 5x normal volume
    cooldown_bars: int = 20
    _last_price: float = 0.0
    _triggered: bool = False
    _trigger_until_bar: int = 0

    def check(self, price: float, volume: float, avg_volume: float, bar_idx: int) -> tuple[bool, str]:
        """Check for extreme conditions.

        Returns (ok, reason). If not ok, skip this bar.
        """
        # Check if in cooldown
        if self._triggered and bar_idx < self._trigger_until_bar:
            return False, f"CircuitBreaker_cooldown_until_bar={self._trigger_until_bar}"
        elif self._triggered:
            self._triggered = False

        if self._last_price > 0:
            price_change = abs(price - self._last_price) / self._last_price
            if price_change > self.max_price_change_pct:
                self._triggered = True
                self._trigger_until_bar = bar_idx + self.cooldown_bars
                self._last_price = price
                return False, f"CircuitBreaker_price_spike={price_change:.1%}"

        if avg_volume > 0 and volume > avg_volume * self.max_volume_spike:
            self._triggered = True
            self._trigger_until_bar = bar_idx + self.cooldown_bars
            self._last_price = price
            return False, f"CircuitBreaker_volume_spike={volume/avg_volume:.1f}x"

        self._last_price = price
        return True, "ok"


# ── 6. Survival Mode ──────────────────────────────────────────────

@dataclass
class SurvivalMode:
    """Auto-deleverage and reduce exposure when losing."""
    drawdown_threshold: float = -0.10  # -10% drawdown triggers
    recovery_threshold: float = -0.05  # -5% to exit survival
    _active: bool = False
    _leverage_mult: float = 1.0

    def check(self, current_drawdown: float) -> tuple[bool, float]:
        """Check if survival mode should activate.

        Returns (is_active, leverage_multiplier).
        """
        if not self._active and current_drawdown < self.drawdown_threshold:
            self._active = True
            self._leverage_mult = 0.5  # halve leverage
        elif self._active and current_drawdown > self.recovery_threshold:
            self._active = False
            self._leverage_mult = 1.0

        return self._active, self._leverage_mult


# ── Stability Layer (combines all guards) ─────────────────────────

class StabilityLayer:
    """Unified stability layer combining all guards."""

    def __init__(self):
        self.freeze_guard = FreezeGuard()
        self.concentration_guard = ConcentrationGuard()
        self.drift_guard = DriftHardGuard()
        self.regime_lock = RegimeStabilityLock()
        self.circuit_breaker = CircuitBreaker()
        self.survival_mode = SurvivalMode()

    def check_all(
        self,
        *,
        symbol: str,
        regime: str,
        bar_idx: int,
        price: float,
        volume: float,
        avg_volume: float,
        current_drawdown: float,
        allocations: dict[str, float] | None = None,
    ) -> dict[str, Any]:
        """Run all stability checks.

        Returns dict with:
            - ok: bool (all checks passed)
            - effective_regime: str
            - leverage_mult: float
            - warnings: list[str]
            - blocked: bool
            - block_reason: str
        """
        warnings = []
        blocked = False
        block_reason = ""

        # 1. Circuit breaker
        cb_ok, cb_reason = self.circuit_breaker.check(price, volume, avg_volume, bar_idx)
        if not cb_ok:
            blocked = True
            block_reason = cb_reason
            warnings.append(cb_reason)

        # 2. Drift guard
        drift_ok, drift_reason = self.drift_guard.check()
        if not drift_ok:
            blocked = True
            block_reason = drift_reason
            warnings.append(drift_reason)

        # 3. Regime stability
        effective_regime = self.regime_lock.update(regime, bar_idx)
        if effective_regime != regime:
            warnings.append(f"RegimeLock_{regime}_to_{effective_regime}")

        # 4. Survival mode
        is_survival, leverage_mult = self.survival_mode.check(current_drawdown)
        if is_survival:
            warnings.append(f"SurvivalMode_active_lev={leverage_mult:.1f}")

        # 5. Concentration check
        if allocations:
            fixed_alloc, conc_warnings = self.concentration_guard.check_allocations(allocations)
            warnings.extend(conc_warnings)

        return {
            "ok": not blocked,
            "blocked": blocked,
            "block_reason": block_reason,
            "effective_regime": effective_regime,
            "leverage_mult": leverage_mult,
            "is_survival": is_survival,
            "warnings": warnings,
        }
