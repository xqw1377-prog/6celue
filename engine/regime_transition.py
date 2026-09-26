"""Regime Transition Predictor — Predict regime shifts before they complete.

Instead of reacting to regime changes, predict them using:
1. Transition probability matrix (base rates)
2. Feature adjustments (volatility, volume, EMA curvature)
3. Early warning signals

Output: P(TREND), P(CHOP), P(HYBRID) + shift direction
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any


def _safe(v: float, default: float = 0.0) -> float:
    if v is None or (isinstance(v, float) and (math.isnan(v) or math.isinf(v))):
        return default
    return float(v)


@dataclass
class TransitionPrediction:
    current_regime: str
    p_trend: float       # probability of TREND next period
    p_chop: float        # probability of CHOP next period
    p_hybrid: float      # probability of HYBRID next period
    shift_pressure: float  # 0-1: how likely a shift is imminent
    shift_direction: str   # TO_TREND / TO_CHOP / STABLE
    warning: str         # DE-RISK_TREND / PREPARE_BREAKOUT / NORMAL
    reason: str


# Base transition probabilities (from empirical observation)
# These represent typical regime persistence
BASE_TRANSITIONS = {
    "STRONG_UPTREND": {"STRONG_UPTREND": 0.75, "RANGE": 0.15, "TRANSITION": 0.10},
    "STRONG_DOWNTREND": {"STRONG_DOWNTREND": 0.75, "RANGE": 0.15, "TRANSITION": 0.10},
    "RANGE": {"RANGE": 0.70, "STRONG_UPTREND": 0.10, "STRONG_DOWNTREND": 0.10, "TRANSITION": 0.10},
    "TRANSITION": {"TRANSITION": 0.50, "STRONG_UPTREND": 0.20, "STRONG_DOWNTREND": 0.15, "RANGE": 0.15},
}


def compute_shift_pressure(
    *,
    adx: float,
    adx_prev: float,
    k_ratio: float,
    e_ratio: float,
    volume_ratio: float,
    volume_ratio_prev: float,
    ema_curvature: float,  # rate of change of EMA slope
) -> tuple[float, str]:
    """Detect if a regime shift is imminent.

    Returns (pressure_score 0-1, direction).
    """
    adx = _safe(adx)
    adx_prev = _safe(adx_prev)
    k = _safe(k_ratio)
    e = _safe(e_ratio)
    vol = _safe(volume_ratio)
    vol_prev = _safe(volume_ratio_prev)
    curv = _safe(ema_curvature)

    score = 0.0
    direction = "STABLE"

    # ADX rising = trend building
    adx_delta = adx - adx_prev
    if adx_delta > 3.0:
        score += 0.3
        direction = "TO_TREND"
    elif adx_delta < -3.0:
        score += 0.2
        direction = "TO_CHOP"

    # Volume expansion = breakout imminent
    vol_delta = vol - vol_prev
    if vol_delta > 0.5 and vol > 1.5:
        score += 0.25
        if direction == "STABLE":
            direction = "TO_TREND"

    # High k/e = displacement happening
    if k > 1.2 and e > 1.0:
        score += 0.25
        if direction == "STABLE":
            direction = "TO_TREND"

    # EMA curvature flip = trend exhaustion
    if abs(curv) > 0.001:
        score += 0.2
        if curv < 0 and direction == "TO_TREND":
            direction = "TO_CHOP"  # curvature opposing trend = exhaustion

    return min(1.0, score), direction


def predict_transition(
    *,
    current_regime: str,
    adx: float,
    adx_prev: float,
    k_ratio: float,
    e_ratio: float,
    volume_ratio: float,
    volume_ratio_prev: float,
    ema_curvature: float,
    volatility: float,
    volatility_prev: float,
) -> TransitionPrediction:
    """Predict next regime based on current state and features."""

    # Get base transition probabilities
    base = BASE_TRANSITIONS.get(current_regime, BASE_TRANSITIONS["RANGE"])
    p_trend = base.get("STRONG_UPTREND", 0.1) + base.get("STRONG_DOWNTREND", 0.1)
    p_chop = base.get("RANGE", 0.5)
    p_hybrid = base.get("TRANSITION", 0.2)

    # Adjust based on features
    pressure, direction = compute_shift_pressure(
        adx=adx, adx_prev=adx_prev,
        k_ratio=k_ratio, e_ratio=e_ratio,
        volume_ratio=volume_ratio, volume_ratio_prev=volume_ratio_prev,
        ema_curvature=ema_curvature,
    )

    # Volatility spike → more likely TREND
    vol = _safe(volatility)
    vol_prev = _safe(volatility_prev)
    if vol > vol_prev * 1.3:
        p_trend += 0.15
        p_chop -= 0.10

    # Volume collapse → more likely CHOP
    if volume_ratio < 0.7:
        p_chop += 0.15
        p_trend -= 0.10

    # Normalize
    total = p_trend + p_chop + p_hybrid
    if total > 0:
        p_trend /= total
        p_chop /= total
        p_hybrid /= total

    # Early warning
    warning = "NORMAL"
    if p_chop > 0.6 and current_regime in ("STRONG_UPTREND", "STRONG_DOWNTREND"):
        warning = "DE-RISK_TREND"
    elif p_trend > 0.6 and current_regime == "RANGE":
        warning = "PREPARE_BREAKOUT"

    # Reason
    reason = f"p_trend={p_trend:.2f} p_chop={p_chop:.2f} pressure={pressure:.2f} dir={direction}"

    return TransitionPrediction(
        current_regime=current_regime,
        p_trend=round(p_trend, 3),
        p_chop=round(p_chop, 3),
        p_hybrid=round(p_hybrid, 3),
        shift_pressure=round(pressure, 3),
        shift_direction=direction,
        warning=warning,
        reason=reason,
    )
