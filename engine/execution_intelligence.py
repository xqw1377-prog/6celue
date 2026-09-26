"""Execution Intelligence Layer — Evaluate signal quality before execution.

Three components:
1. BreakoutQualityScore: rate breakout strength (0-1)
2. FakeBreakoutFilter: reject weak/false breakouts
3. EntryDelayController: delay entry until confirmation

Output: EXECUTE / DELAY / REJECT
"""
from __future__ import annotations

import math
from dataclasses import dataclass


def _safe(v: float, default: float = 0.0) -> float:
    if v is None or (isinstance(v, float) and (math.isnan(v) or math.isinf(v))):
        return default
    return float(v)


@dataclass
class ExecutionDecision:
    action: str          # EXECUTE / DELAY / REJECT
    quality_score: float  # 0-1
    reason: str
    delay_bars: int      # how many bars to wait (if DELAY)


def compute_breakout_quality(
    *,
    volume_ratio: float,
    volume_ma: float,
    momentum: float,
    momentum_prev: float,
    atr: float,
    atr_prev: float,
    adx: float,
    k_ratio: float,
    e_ratio: float,
) -> float:
    """Score breakout quality 0-1.

    Higher = stronger breakout confirmation.
    """
    score = 0.0

    # 1. Volume confirmation (0.3)
    vol = _safe(volume_ratio)
    vol_ma = _safe(volume_ma)
    if vol_ma > 0 and vol > vol_ma * 1.5:
        score += 0.3
    elif vol_ma > 0 and vol > vol_ma * 1.2:
        score += 0.15

    # 2. Momentum persistence (0.25)
    mom = _safe(momentum)
    mom_prev = _safe(momentum_prev)
    if mom > mom_prev and mom > 50:
        score += 0.25
    elif mom > mom_prev:
        score += 0.1

    # 3. ATR expansion (0.25)
    atr_val = _safe(atr)
    atr_prev_val = _safe(atr_prev)
    if atr_prev_val > 0 and atr_val > atr_prev_val * 1.2:
        score += 0.25
    elif atr_prev_val > 0 and atr_val > atr_prev_val * 1.0:
        score += 0.1

    # 4. Displacement strength (0.2)
    k = _safe(k_ratio)
    e = _safe(e_ratio)
    if k > 1.5 and e > 1.0:
        score += 0.2
    elif k > 1.0 and e > 0.5:
        score += 0.1

    return min(1.0, score)


def check_fake_breakout(
    *,
    price: float,
    high: float,
    low: float,
    open_price: float,
    close: float,
    volume_ratio: float,
    momentum: float,
    momentum_prev: float,
) -> tuple[bool, str]:
    """Check if current breakout looks fake.

    Returns (is_fake, reason).
    """
    price = _safe(price)
    high = _safe(high)
    low = _safe(low)
    open_p = _safe(open_price)
    close_p = _safe(close)
    vol = _safe(volume_ratio)
    mom = _safe(momentum)
    mom_prev = _safe(momentum_prev)

    # 1. Long upper wick = rejection
    if high > 0 and close_p > 0 and open_p > 0:
        body = abs(close_p - open_p)
        upper_wick = high - max(close_p, open_p)
        if body > 0 and upper_wick / body > 2.0:
            return True, "FAKE_upper_wick_rejection"

    # 2. Long lower wick for breakdowns
    if low > 0 and close_p > 0 and open_p > 0:
        body = abs(close_p - open_p)
        lower_wick = min(close_p, open_p) - low
        if body > 0 and lower_wick / body > 2.0:
            return True, "FAKE_lower_wick_rejection"

    # 3. Volume drop during breakout
    if vol < 0.8:
        return True, "FAKE_volume_collapse"

    # 4. Momentum reversal
    if mom < mom_prev * 0.7:
        return True, "FAKE_momentum_decay"

    return False, "CONFIRMED"


def evaluate_execution(
    *,
    signal_type: str,      # BREAKOUT / BREAKDOWN / REVERSION
    quality_score: float,
    is_fake: bool,
    fake_reason: str,
    confirmation_bars: int = 0,
    min_quality: float = 0.5,
    min_confirmation: int = 1,
) -> ExecutionDecision:
    """Make final execution decision.

    EXECUTE: signal is strong and confirmed
    DELAY: signal needs more confirmation
    REJECT: signal is weak or fake
    """
    signal_type = str(signal_type or "").upper()

    # Fake breakout → REJECT
    if is_fake:
        return ExecutionDecision(
            action="REJECT",
            quality_score=quality_score,
            reason=fake_reason,
            delay_bars=0,
        )

    # Breakout signals need higher quality
    if signal_type in ("BREAKOUT", "BREAKDOWN"):
        if quality_score < min_quality:
            return ExecutionDecision(
                action="REJECT",
                quality_score=quality_score,
                reason=f"Breakout_quality={quality_score:.2f}<{min_quality}",
                delay_bars=0,
            )
        if confirmation_bars < min_confirmation:
            return ExecutionDecision(
                action="DELAY",
                quality_score=quality_score,
                reason=f"Breakout_need_{min_confirmation}_confirm_bars",
                delay_bars=min_confirmation - confirmation_bars,
            )

    # Reversion signals are OK with lower quality
    if signal_type == "REVERSION":
        if quality_score < 0.3:
            return ExecutionDecision(
                action="REJECT",
                quality_score=quality_score,
                reason=f"Reversion_quality={quality_score:.2f}<0.3",
                delay_bars=0,
            )

    # All checks passed
    return ExecutionDecision(
        action="EXECUTE",
        quality_score=quality_score,
        reason="Quality_confirmed",
        delay_bars=0,
    )
