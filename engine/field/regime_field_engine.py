"""Regime Field Engine — R(t), V(t), A(t) computation per bar.

R(t) ∈ [-1, +1]  — regime level (market structure position)
V(t) = R(t) - R(t-1)  — velocity (trend strengthening/weakening)
A(t) = V(t) - V(t-1)  — acceleration (expansion/collapse)
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from typing import Optional


def _safe(v: float, default: float = 0.0) -> float:
    if v is None or (isinstance(v, float) and (math.isnan(v) or math.isinf(v))):
        return default
    return float(v)


@dataclass
class FieldState:
    """Per-symbol regime field state."""
    symbol: str = ""
    r: float = 0.0           # regime level [-1, +1]
    v: float = 0.0           # velocity (dR/dt)
    a: float = 0.0           # acceleration (dV/dt)
    r_prev: float = 0.0      # previous R for velocity calc
    v_prev: float = 0.0      # previous V for acceleration calc
    timestamp_ms: int = 0
    bar_count: int = 0

    # Component scores for explainability
    ema_score: float = 0.0
    breadth_score: float = 0.0
    momentum_score: float = 0.0
    adx_score: float = 0.0


def ema_alignment_score(ema50: float, ema200: float, slope_pct: float, slope_min: float = 0.0002) -> float:
    """+1 bullish, -1 bearish, 0 neutral."""
    e50 = _safe(ema50)
    e200 = _safe(ema200)
    slope = _safe(slope_pct)
    if e50 <= 0 or e200 <= 0:
        return 0.0
    if e50 > e200 and slope >= slope_min:
        return 1.0
    if e50 < e200 and slope <= -slope_min:
        return -1.0
    return 0.0


def breadth_score(up_ratio: float) -> float:
    """Map [0,1] → [-1,+1]. 0.5 → 0."""
    r = _safe(up_ratio)
    return max(-1.0, min(1.0, (r - 0.5) * 2.0))


def momentum_score_normalized(dir_str: str, score: float) -> float:
    """Map UP/DOWN/FLAT + score 0-100 → [-1,+1]."""
    d = str(dir_str or "").upper()
    s = _safe(score)
    raw = s / 100.0
    if d == "UP":
        return min(1.0, raw)
    elif d == "DOWN":
        return max(-1.0, -raw)
    return 0.0


def adx_strength_score(adx: float) -> float:
    """Map ADX → [0, 1]. ADX 20 → 0, ADX 50 → 1."""
    a = _safe(adx)
    return max(0.0, min(1.0, (a - 20.0) / 30.0))


def compute_regime_score(
    ema50: float,
    ema200: float,
    ema200_slope_pct: float,
    breadth_up_ratio: float,
    momentum_dir: str,
    momentum_score: float,
    adx: float,
    w_ema: float = 0.35,
    w_breadth: float = 0.25,
    w_momentum: float = 0.20,
    w_adx: float = 0.20,
) -> tuple[float, float, float, float, float]:
    """Compute regime_score and component scores.

    Returns: (regime_score, ema_s, breadth_s, momentum_s, adx_s)
    """
    ema_s = ema_alignment_score(ema50, ema200, ema200_slope_pct)
    br_s = breadth_score(breadth_up_ratio)
    mom_s = momentum_score_normalized(momentum_dir, momentum_score)
    adx_s = adx_strength_score(adx)

    # ADX is direction-agnostic, use sign from dominant direction
    direction_sign = 1.0 if ema_s > 0 or (ema_s == 0 and mom_s > 0) else (
        -1.0 if ema_s < 0 or (ema_s == 0 and mom_s < 0) else 0.0
    )
    adx_directional = adx_s * direction_sign

    raw = w_ema * ema_s + w_breadth * br_s + w_momentum * mom_s + w_adx * adx_directional
    r = max(-1.0, min(1.0, raw))

    return r, ema_s, br_s, mom_s, adx_s


def update_field_state(
    state: FieldState,
    *,
    ema50: float,
    ema200: float,
    ema200_slope_pct: float,
    breadth_up_ratio: float,
    momentum_dir: str,
    momentum_score: float,
    adx: float,
    timestamp_ms: int = 0,
) -> FieldState:
    """Update field state with new bar data. Returns updated state."""
    r, ema_s, br_s, mom_s, adx_s = compute_regime_score(
        ema50=ema50,
        ema200=ema200,
        ema200_slope_pct=ema200_slope_pct,
        breadth_up_ratio=breadth_up_ratio,
        momentum_dir=momentum_dir,
        momentum_score=momentum_score,
        adx=adx,
    )

    # V(t) = R(t) - R(t-1)
    v = r - state.r_prev

    # A(t) = V(t) - V(t-1)
    a = v - state.v_prev

    # Update state
    state.r_prev = state.r
    state.v_prev = state.v
    state.r = r
    state.v = v
    state.a = a
    state.timestamp_ms = timestamp_ms
    state.bar_count += 1

    # Component scores
    state.ema_score = ema_s
    state.breadth_score = br_s
    state.momentum_score = mom_s
    state.adx_score = adx_s

    return state


class RegimeFieldEngine:
    """Manages field states for multiple symbols."""

    def __init__(self):
        self._states: dict[str, FieldState] = {}

    def get_state(self, symbol: str) -> FieldState:
        sym = str(symbol or "").upper()
        if sym not in self._states:
            self._states[sym] = FieldState(symbol=sym)
        return self._states[sym]

    def update(
        self,
        symbol: str,
        *,
        ema50: float,
        ema200: float,
        ema200_slope_pct: float,
        breadth_up_ratio: float,
        momentum_dir: str,
        momentum_score: float,
        adx: float,
        timestamp_ms: int = 0,
    ) -> FieldState:
        state = self.get_state(symbol)
        return update_field_state(
            state,
            ema50=ema50,
            ema200=ema200,
            ema200_slope_pct=ema200_slope_pct,
            breadth_up_ratio=breadth_up_ratio,
            momentum_dir=momentum_dir,
            momentum_score=momentum_score,
            adx=adx,
            timestamp_ms=timestamp_ms,
        )

    def get_all_states(self) -> dict[str, FieldState]:
        return dict(self._states)
