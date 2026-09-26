"""Signal Arbiter — Route between Mean Reversion and Trend Breakout.

Core logic:
    CHOP/RANGE   → Mean Reversion (existing 4H edge touch)
    STRONG_TREND → Trend Breakout (new momentum signals)
    TRANSITION   → Both allowed, but reduced size

This is the "strategy router" that makes the system adaptive.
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
class ArbitratedSignal:
    """Final signal after arbitration."""
    signal_type: str       # REVERSION / BREAKOUT / NONE
    side: str              # LONG / SHORT
    regime: str            # which regime generated this
    confidence: float      # 0-1
    size_mult: float       # position size multiplier
    reason: str


def arbitrate(
    *,
    regime: str,
    reversion_side: str,     # from 4H edge touch: LONG / SHORT / ""
    breakout_side: str,      # from trend breakout: LONG / SHORT / ""
    reversion_blocked: bool = False,
    breakout_blocked: bool = False,
    transition_size_mult: float = 0.5,
) -> ArbitratedSignal:
    """Decide which signal to use based on regime.

    Rules:
    1. STRONG_TREND + breakout available → use breakout (trend dominates)
    2. STRONG_TREND + no breakout → block reversion (don't counter-trend)
    3. RANGE/CHOP + reversion available → use reversion
    4. TRANSITION → allow both with reduced size
    """
    regime = str(regime or "").upper()
    rev = str(reversion_side or "").upper()
    brk = str(breakout_side or "").upper()

    # STRONG_TREND: prefer breakout, block reversion
    if regime in ("STRONG_UPTREND", "STRONG_DOWNTREND"):
        if brk:
            return ArbitratedSignal(
                signal_type="BREAKOUT",
                side=brk,
                regime=regime,
                confidence=0.8,
                size_mult=1.0,
                reason=f"Breakout_in_{regime}",
            )
        # No breakout signal → don't trade (don't counter-trend)
        return ArbitratedSignal(
            signal_type="NONE",
            side="",
            regime=regime,
            confidence=0.0,
            size_mult=0.0,
            reason=f"No_breakout_in_{regime}_skip",
        )

    # RANGE/CHOP: use reversion
    if regime in ("RANGE", "CHOP"):
        if rev and not reversion_blocked:
            return ArbitratedSignal(
                signal_type="REVERSION",
                side=rev,
                regime=regime,
                confidence=0.7,
                size_mult=1.0,
                reason=f"Reversion_in_{regime}",
            )
        return ArbitratedSignal(
            signal_type="NONE",
            side="",
            regime=regime,
            confidence=0.0,
            size_mult=0.0,
            reason=f"No_signal_in_{regime}",
        )

    # TRANSITION: allow both with reduced size
    if regime == "TRANSITION":
        if brk and not breakout_blocked:
            return ArbitratedSignal(
                signal_type="BREAKOUT",
                side=brk,
                regime=regime,
                confidence=0.6,
                size_mult=transition_size_mult,
                reason=f"Breakout_in_TRANSITION",
            )
        if rev and not reversion_blocked:
            return ArbitratedSignal(
                signal_type="REVERSION",
                side=rev,
                regime=regime,
                confidence=0.5,
                size_mult=transition_size_mult,
                reason=f"Reversion_in_TRANSITION",
            )
        return ArbitratedSignal(
            signal_type="NONE",
            side="",
            regime=regime,
            confidence=0.0,
            size_mult=0.0,
            reason=f"No_signal_in_TRANSITION",
        )

    # Default: no signal
    return ArbitratedSignal(
        signal_type="NONE",
        side="",
        regime=regime,
        confidence=0.0,
        size_mult=0.0,
        reason=f"Unknown_regime_{regime}",
    )
