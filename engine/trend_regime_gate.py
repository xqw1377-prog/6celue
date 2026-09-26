"""Unified Regime Engine - Market Understanding Layer.

Merges SymbolBias + Breadth + Momentum + ADX/k/e into a single regime
classification that drives entry gating in the strategy chain.

Output regimes:
    TREND_BULL  — Bullish trend, block SHORT reversals
    TREND_BEAR  — Bearish trend, block LONG reversals
    HYBRID      — Mixed signals, no hard block
    CHOP        — Range-bound, allow mean-reversion

This is a SPES-layer component. It participates in backtest,
so Backtest = Live is preserved.
"""
from __future__ import annotations

import math
from dataclasses import dataclass


@dataclass
class RegimeAssessment:
    regime: str          # TREND_BULL / TREND_BEAR / HYBRID / CHOP
    adx: float
    k_ratio: float
    e_ratio: float
    ema50: float
    ema200: float
    ema200_slope_pct: float
    symbol_bias: str
    breadth_mode: str    # BULLISH / BEARISH / MIXED / UNKNOWN
    breadth_up_ratio: float
    momentum_dir: str    # UP / DOWN / FLAT
    momentum_score: float
    trend_score: float   # 0-1 continuous
    chop_score: float    # 0-1 continuous
    reason: str


def _safe(v: float, default: float = 0.0) -> float:
    if v is None or math.isnan(v) or math.isinf(v):
        return default
    return float(v)


def classify_regime(
    *,
    adx: float = 0.0,
    k_ratio: float = 0.0,
    e_ratio: float = 0.0,
    ema50: float = 0.0,
    ema200: float = 0.0,
    ema200_slope_pct: float = 0.0,
    symbol_bias: str = "",
    breadth_mode: str = "",
    breadth_up_ratio: float = 0.0,
    momentum_dir: str = "",
    momentum_score: float = 0.0,
    adx_trend_threshold: float = 25.0,
    adx_strong_threshold: float = 35.0,
    ke_trend_threshold: float = 1.4,
    ema_slope_min: float = 0.0002,
) -> RegimeAssessment:
    """Classify market regime from all available signals.

    Inputs:
        adx, k_ratio, e_ratio      — bar-level displacement/efficiency
        ema50, ema200, slope        — EMA alignment
        symbol_bias                 — EMA-derived bias (STRONG_BULLISH etc.)
        breadth_mode, up_ratio      — market breadth (BULLISH if 90%+ coins up)
        momentum_dir, score         — per-symbol momentum (0-100)

    Output:
        TREND_BULL / TREND_BEAR / HYBRID / CHOP
    """
    adx = _safe(adx)
    k_ratio = _safe(k_ratio)
    e_ratio = _safe(e_ratio)
    ema50 = _safe(ema50)
    ema200 = _safe(ema200)
    ema200_slope_pct = _safe(ema200_slope_pct)
    symbol_bias = str(symbol_bias or "").upper()
    breadth_mode = str(breadth_mode or "").upper()
    breadth_up_ratio = _safe(breadth_up_ratio)
    momentum_dir = str(momentum_dir or "").upper()
    momentum_score = _safe(momentum_score)

    # ── Component 1: EMA Alignment (0-1) ───────────────────────────
    # Strongest signal for trend direction
    ema_bull_score = 0.0
    ema_bear_score = 0.0
    if symbol_bias == "STRONG_BULLISH":
        ema_bull_score = 1.0
    elif symbol_bias == "BULLISH":
        ema_bull_score = 0.7
    elif symbol_bias == "STRONG_BEARISH":
        ema_bear_score = 1.0
    elif symbol_bias == "BEARISH":
        ema_bear_score = 0.7
    elif ema50 > 0 and ema200 > 0:
        if ema50 > ema200 and ema200_slope_pct >= ema_slope_min:
            ema_bull_score = min(1.0, ema200_slope_pct / (ema_slope_min * 3))
        elif ema50 < ema200 and ema200_slope_pct <= -ema_slope_min:
            ema_bear_score = min(1.0, abs(ema200_slope_pct) / (ema_slope_min * 3))

    # ── Component 2: Breadth (0-1) ─────────────────────────────────
    # Market-wide directional consensus
    breadth_bull_score = 0.0
    breadth_bear_score = 0.0
    if breadth_mode == "BULLISH" or breadth_up_ratio >= 0.90:
        breadth_bull_score = min(1.0, breadth_up_ratio)
    elif breadth_mode == "BEARISH" or breadth_up_ratio <= 0.10:
        breadth_bear_score = min(1.0, 1.0 - breadth_up_ratio)
    elif breadth_up_ratio > 0.0:
        # Mixed: slight bias toward the majority direction
        if breadth_up_ratio > 0.6:
            breadth_bull_score = (breadth_up_ratio - 0.5) * 2.0  # 0.2 at 0.6, 1.0 at 1.0
        elif breadth_up_ratio < 0.4:
            breadth_bear_score = (0.5 - breadth_up_ratio) * 2.0

    # ── Component 3: Momentum (0-1) ────────────────────────────────
    # Per-symbol directional momentum
    mom_bull_score = 0.0
    mom_bear_score = 0.0
    if momentum_dir == "UP":
        mom_bull_score = min(1.0, momentum_score / 80.0)
    elif momentum_dir == "DOWN":
        mom_bear_score = min(1.0, momentum_score / 80.0)

    # ── Component 4: ADX / Displacement (0-1) ──────────────────────
    # Short-term trend strength
    if adx >= adx_strong_threshold:
        adx_score = 1.0
    elif adx >= adx_trend_threshold:
        adx_score = (adx - adx_trend_threshold) / (adx_strong_threshold - adx_trend_threshold)
    else:
        adx_score = 0.0

    ke_avg = (k_ratio + e_ratio) / 2.0
    if ke_avg >= ke_trend_threshold * 1.5:
        ke_score = 1.0
    elif ke_avg >= ke_trend_threshold:
        ke_score = (ke_avg - ke_trend_threshold) / (ke_trend_threshold * 0.5)
    else:
        ke_score = 0.0

    # ── Unified Trend Score ────────────────────────────────────────
    # Bull score: weighted combination of all bullish signals
    bull_score = (
        ema_bull_score * 0.35
        + breadth_bull_score * 0.25
        + mom_bull_score * 0.20
        + adx_score * 0.10
        + ke_score * 0.10
    )

    # Bear score: weighted combination of all bearish signals
    bear_score = (
        ema_bear_score * 0.35
        + breadth_bear_score * 0.25
        + mom_bear_score * 0.20
        + adx_score * 0.10
        + ke_score * 0.10
    )

    # Overall trend score (direction-agnostic magnitude)
    trend_score = max(bull_score, bear_score)

    # ── Chop Score ─────────────────────────────────────────────────
    # Low ADX + low displacement + flat EMA = choppy
    if adx <= 15.0:
        low_adx_score = 1.0
    elif adx <= adx_trend_threshold:
        low_adx_score = (adx_trend_threshold - adx) / (adx_trend_threshold - 15.0)
    else:
        low_adx_score = 0.0

    if ke_avg <= 0.6:
        low_ke_score = 1.0
    elif ke_avg <= ke_trend_threshold:
        low_ke_score = (ke_trend_threshold - ke_avg) / (ke_trend_threshold - 0.6)
    else:
        low_ke_score = 0.0

    ema_flat_score = 0.0
    if symbol_bias in {"STRONG_BULLISH", "STRONG_BEARISH", "BULLISH", "BEARISH"}:
        ema_flat_score = 0.0
    elif ema50 > 0 and ema200 > 0:
        dist = abs(ema50 - ema200) / ema200
        if dist < 0.005:
            ema_flat_score = 1.0
        elif dist < 0.02:
            ema_flat_score = (0.02 - dist) / 0.015

    chop_score = low_adx_score * 0.35 + low_ke_score * 0.30 + ema_flat_score * 0.35

    # ── Regime Decision ────────────────────────────────────────────
    # Direction-aware: distinguishes TREND_BULL from TREND_BEAR
    CHOP_THRESHOLD = 0.6
    TREND_THRESHOLD = 0.5

    if bull_score >= TREND_THRESHOLD and bull_score > bear_score:
        regime = "TREND_BULL"
        reason = f"bull={bull_score:.2f} (ema={ema_bull_score:.1f}, breadth={breadth_bull_score:.1f}, mom={mom_bull_score:.1f})"
    elif bear_score >= TREND_THRESHOLD and bear_score > bull_score:
        regime = "TREND_BEAR"
        reason = f"bear={bear_score:.2f} (ema={ema_bear_score:.1f}, breadth={breadth_bear_score:.1f}, mom={mom_bear_score:.1f})"
    elif chop_score >= CHOP_THRESHOLD:
        regime = "CHOP"
        reason = f"chop={chop_score:.2f} (adx={adx:.1f}, ke={ke_avg:.2f})"
    else:
        regime = "HYBRID"
        reason = f"bull={bull_score:.2f}, bear={bear_score:.2f}, chop={chop_score:.2f}"

    return RegimeAssessment(
        regime=regime,
        adx=adx,
        k_ratio=k_ratio,
        e_ratio=e_ratio,
        ema50=ema50,
        ema200=ema200,
        ema200_slope_pct=ema200_slope_pct,
        symbol_bias=symbol_bias,
        breadth_mode=breadth_mode,
        breadth_up_ratio=breadth_up_ratio,
        momentum_dir=momentum_dir,
        momentum_score=momentum_score,
        trend_score=trend_score,
        chop_score=chop_score,
        reason=reason,
    )


def should_block_countertrend(
    regime: RegimeAssessment,
    side: str,
    trend_alignment: str,
) -> tuple[bool, str]:
    """Decide whether to block a countertrend entry based on regime.

    TREND_BULL → block SHORT reversals
    TREND_BEAR → block LONG reversals
    CHOP → allow mean-reversion (no block)
    HYBRID → no hard block (could reduce size upstream)
    """
    side = str(side or "").upper()
    trend_alignment = str(trend_alignment or "").upper()

    if trend_alignment != "COUNTERTREND":
        return False, ""

    if regime.regime == "TREND_BULL" and side == "SHORT":
        return True, f"Regime_Block_SHORT_in_TREND_BULL ({regime.reason})"

    if regime.regime == "TREND_BEAR" and side == "LONG":
        return True, f"Regime_Block_LONG_in_TREND_BEAR ({regime.reason})"

    return False, ""
