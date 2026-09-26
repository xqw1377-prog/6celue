"""Daily Adjuster - Small parameter tuning based on online stats.

Weak updates only: adjusts DESE/ATR/trailing within strict bounds.
Never changes entry logic, signal generation, or strategy structure.

Rules:
- Max daily change: 5% of current value
- Only adjusts: dese_threshold, atr_sl, trailing_step
- Requires minimum 5 trades before adjusting
"""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]

MAX_DAILY_CHANGE_PCT = 0.05
MIN_TRADES_FOR_ADJUST = 5

# Boundaries
DESE_K_MIN = 0.10
DESE_K_MAX = 0.80
ATR_SL_MIN = 5.0
ATR_SL_MAX = 30.0
TRAIL_MIN = 0.05
TRAIL_MAX = 0.50


def adjust_dese_k(
    current_k: float,
    false_kill_rate: float,
    trades: int,
    target_false_kill: float = 0.10,
) -> tuple[float, str]:
    """Adjust DESE k based on false kill rate.

    Returns:
        (new_k, reason)
    """
    if trades < MIN_TRADES_FOR_ADJUST:
        return current_k, f"insufficient trades ({trades} < {MIN_TRADES_FOR_ADJUST})"

    error = false_kill_rate - target_false_kill
    max_change = current_k * MAX_DAILY_CHANGE_PCT

    if abs(error) < 0.02:
        return current_k, "within tolerance"

    adjustment = error * 0.5  # conservative scaling
    adjustment = max(-max_change, min(max_change, adjustment))

    new_k = current_k + adjustment
    new_k = max(DESE_K_MIN, min(DESE_K_MAX, new_k))

    reason = f"false_kill={false_kill_rate:.2%} target={target_false_kill:.2%} adj={adjustment:+.4f}"
    return new_k, reason


def adjust_atr_sl(
    current_atr_sl: float,
    avg_loss_r: float,
    trades: int,
    target_avg_loss: float = -0.8,
) -> tuple[float, str]:
    """Adjust ATR stop loss multiplier.

    If avg loss is worse than target (more negative), tighten stop.
    If avg loss is better than target, can loosen slightly.
    """
    if trades < MIN_TRADES_FOR_ADJUST:
        return current_atr_sl, f"insufficient trades ({trades})"

    error = avg_loss_r - target_avg_loss  # positive = loss is better than target
    max_change = current_atr_sl * MAX_DAILY_CHANGE_PCT

    if abs(error) < 0.1:
        return current_atr_sl, "within tolerance"

    # Negative error = losses too big → tighten (decrease atr_sl)
    adjustment = -error * 0.3
    adjustment = max(-max_change, min(max_change, adjustment))

    new_atr_sl = current_atr_sl + adjustment
    new_atr_sl = max(ATR_SL_MIN, min(ATR_SL_MAX, new_atr_sl))

    reason = f"avg_loss={avg_loss_r:.3f}R target={target_avg_loss:.3f}R adj={adjustment:+.4f}"
    return new_atr_sl, reason


def adjust_trailing_step(
    current_trail: float,
    avg_win_r: float,
    trades: int,
    target_avg_win: float = 0.3,
) -> tuple[float, str]:
    """Adjust trailing step.

    If avg win is below target, loosen trailing (increase step).
    If avg win is above target, can tighten slightly.
    """
    if trades < MIN_TRADES_FOR_ADJUST:
        return current_trail, f"insufficient trades ({trades})"

    error = avg_win_r - target_avg_win
    max_change = current_trail * MAX_DAILY_CHANGE_PCT

    if abs(error) < 0.05:
        return current_trail, "within tolerance"

    # Positive error = wins are big enough → can tighten trailing
    adjustment = error * 0.2
    adjustment = max(-max_change, min(max_change, adjustment))

    new_trail = current_trail + adjustment
    new_trail = max(TRAIL_MIN, min(TRAIL_MAX, new_trail))

    reason = f"avg_win={avg_win_r:.3f}R target={target_avg_win:.3f}R adj={adjustment:+.4f}"
    return new_trail, reason


def run_daily_adjustment(
    symbol: str,
    current_params: dict[str, Any],
    daily_stats: dict[str, Any],
) -> dict[str, Any]:
    """Run daily adjustment for a single coin.

    Args:
        symbol: coin symbol
        current_params: current strategy parameters
        daily_stats: today's aggregated stats

    Returns:
        {new_params, adjustments, reasons}
    """
    trades = int(daily_stats.get("trades", 0) or 0)
    false_kill_rate = float(daily_stats.get("false_kill_rate", 0) or 0)
    avg_loss_r = float(daily_stats.get("avg_loss_r", -1.0) or -1.0)
    avg_win_r = float(daily_stats.get("avg_win_r", 0.0) or 0.0)

    current_dese = float(current_params.get("dese_threshold", 0.2) or 0.2)
    current_atr = float(current_params.get("atr_sl_multiplier", 15.0) or 15.0)
    current_trail = float(current_params.get("trailing_step", 0.2) or 0.2)

    new_dese, reason_dese = adjust_dese_k(current_dese, false_kill_rate, trades)
    new_atr, reason_atr = adjust_atr_sl(current_atr, avg_loss_r, trades)
    new_trail, reason_trail = adjust_trailing_step(current_trail, avg_win_r, trades)

    new_params = dict(current_params)
    adjustments = {}
    reasons = {}

    if abs(new_dese - current_dese) > 1e-6:
        new_params["dese_threshold"] = round(new_dese, 4)
        adjustments["dese_threshold"] = round(new_dese - current_dese, 4)
        reasons["dese_threshold"] = reason_dese

    if abs(new_atr - current_atr) > 1e-6:
        new_params["atr_sl_multiplier"] = round(new_atr, 4)
        adjustments["atr_sl_multiplier"] = round(new_atr - current_atr, 4)
        reasons["atr_sl_multiplier"] = reason_atr

    if abs(new_trail - current_trail) > 1e-6:
        new_params["trailing_step"] = round(new_trail, 4)
        adjustments["trailing_step"] = round(new_trail - current_trail, 4)
        reasons["trailing_step"] = reason_trail

    return {
        "symbol": symbol,
        "new_params": new_params,
        "adjustments": adjustments,
        "reasons": reasons,
        "trades_used": trades,
        "has_changes": bool(adjustments),
    }
