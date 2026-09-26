"""Regime Surface Collector — per-bar continuous regime_score for 23 coins.

Output: regime_surface[symbol] = np.ndarray of shape (N_bars,), values in [-1, +1]

Inputs (all already computed in trader/strategy_chain):
    ema50, ema200, ema200_slope_pct  — EMA alignment
    breadth_up_ratio                  — market breadth
    momentum_dir, momentum_score      — per-symbol momentum
    adx                               — ADX trend strength

Usage:
    # From strategy chain replay
    surface = collect_regime_surface_from_events(events, symbols)

    # From raw bar data + managers
    surface = collect_regime_surface(bars_by_symbol, breadth_series, momentum_series)
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any

import numpy as np


def _safe(v: float, default: float = 0.0) -> float:
    if v is None or (isinstance(v, float) and (math.isnan(v) or math.isinf(v))):
        return default
    return float(v)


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
) -> float:
    """Single regime_score ∈ [-1, +1].

    +1 = strong bull structure
     0 = chop / mixed
    -1 = strong bear structure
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
    return max(-1.0, min(1.0, raw))


@dataclass
class RegimeSurfaceResult:
    symbols: list[str]
    timestamps: list[int]          # ms, aligned across all symbols
    surface: dict[str, np.ndarray] # symbol → (N,) array of regime_score
    stability: dict[str, float]    # symbol → 1 - std(regime_score)
    flip_rate: dict[str, float]    # symbol → sign changes / N
    mean_score: dict[str, float]   # symbol → mean(regime_score)


def analyze_surface(surface: dict[str, np.ndarray]) -> RegimeSurfaceResult:
    """Compute stability, flip_rate, mean from a raw surface."""
    symbols = sorted(surface.keys())
    stability = {}
    flip_rate = {}
    mean_score = {}

    for sym in symbols:
        arr = surface[sym]
        if len(arr) < 2:
            stability[sym] = 0.0
            flip_rate[sym] = 0.0
            mean_score[sym] = 0.0
            continue
        stability[sym] = float(1.0 - np.std(arr))
        sign_changes = int(np.sum(np.diff(np.sign(arr)) != 0))
        flip_rate[sym] = float(sign_changes / len(arr))
        mean_score[sym] = float(np.mean(arr))

    return RegimeSurfaceResult(
        symbols=symbols,
        timestamps=[],
        surface=surface,
        stability=stability,
        flip_rate=flip_rate,
        mean_score=mean_score,
    )
