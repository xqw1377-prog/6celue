"""Trend Breakout Engine — Generate trend-following signals.

When market is in STRONG_TREND, instead of waiting for 4H reversal
(which rarely comes), generate momentum/breakout signals.

v5.3 fix: remove 4H edge touch requirement, use momentum + volume + EMA alignment.
"""
from __future__ import annotations

import math
from dataclasses import dataclass


def _safe(v: float, default: float = 0.0) -> float:
    if v is None or (isinstance(v, float) and (math.isnan(v) or math.isinf(v))):
        return default
    return float(v)


@dataclass
class BreakoutSignal:
    side: str              # LONG / SHORT
    signal_type: str       # BREAKOUT / BREAKDOWN
    confidence: float      # 0-1
    entry_price: float
    stop_loss: float
    reason: str


def generate_breakout_signal(
    *,
    regime: str,
    price: float,
    ema50: float,
    ema200: float,
    atr: float,
    adx: float,
    momentum_score: float,
    momentum_dir: str,
    volume_ratio: float,
    h_max_4h: float,
    l_min_4h: float,
    trend_strength: float = 0.0,
    symbol_bias: str = "",
    min_adx: float = 15.0,
    min_momentum: float = 30.0,
    min_volume_ratio: float = 1.0,
    min_trend_strength: float = 2.0,
) -> BreakoutSignal | None:
    """Generate breakout signal in trending markets.

    v5.3: Uses trend_strength + momentum + volume, NOT 4H edge touch.
    """
    regime = str(regime or "").upper()
    price = _safe(price)
    e50 = _safe(ema50)
    e200 = _safe(ema200)
    atr_val = _safe(atr)
    adx_val = _safe(adx)
    mom = _safe(momentum_score)
    mom_dir = str(momentum_dir or "").upper()
    vol = _safe(volume_ratio)
    ts = _safe(trend_strength)
    bias = str(symbol_bias or "").upper()

    if price <= 0:
        return None

    # Compute trend_strength if not provided
    if ts <= 0 and atr_val > 0 and e200 > 0:
        ts = abs(e50 - e200) / atr_val

    # Only generate in strong trends
    if regime == "STRONG_UPTREND":
        # Relaxed conditions: trend_strength OR adx, momentum, volume
        adx_ok = adx_val >= min_adx or ts >= min_trend_strength
        mom_ok = mom >= min_momentum or mom_dir == "UP"
        vol_ok = vol >= min_volume_ratio

        if not (adx_ok and mom_ok and vol_ok):
            return None

        # v5.3: NO 4H edge touch required
        # Breakout = trend is strong + momentum aligned + volume confirming
        stop = price - atr_val * 1.5 if atr_val > 0 else price * 0.98
        confidence = min(1.0, (ts / 3.0) * 0.5 + (mom / 80.0) * 0.3 + (vol / 2.0) * 0.2)
        return BreakoutSignal(
            side="LONG",
            signal_type="BREAKOUT",
            confidence=round(confidence, 3),
            entry_price=price,
            stop_loss=round(stop, 6),
            reason=f"BREAKOUT_LONG_regime={regime}_ts={ts:.2f}_adx={adx_val:.1f}_mom={mom:.0f}_vol={vol:.2f}",
        )

    elif regime == "STRONG_DOWNTREND":
        # Relaxed conditions
        adx_ok = adx_val >= min_adx or ts >= min_trend_strength
        mom_ok = mom >= min_momentum or mom_dir == "DOWN"
        vol_ok = vol >= min_volume_ratio

        if not (adx_ok and mom_ok and vol_ok):
            return None

        # v5.3: NO 4H edge touch required
        stop = price + atr_val * 1.5 if atr_val > 0 else price * 1.02
        confidence = min(1.0, (ts / 3.0) * 0.5 + (mom / 80.0) * 0.3 + (vol / 2.0) * 0.2)
        return BreakoutSignal(
            side="SHORT",
            signal_type="BREAKDOWN",
            confidence=round(confidence, 3),
            entry_price=price,
            stop_loss=round(stop, 6),
            reason=f"BREAKDOWN_SHORT_regime={regime}_ts={ts:.2f}_adx={adx_val:.1f}_mom={mom:.0f}_vol={vol:.2f}",
        )

    return None
