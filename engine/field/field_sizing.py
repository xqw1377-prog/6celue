"""Field Sizing — Position size driven by R/V/A dynamics.

size = base × trend_factor × risk_factor × accel_penalty
"""
from __future__ import annotations

import math


def _safe(v: float, default: float = 0.0) -> float:
    if v is None or (isinstance(v, float) and (math.isnan(v) or math.isinf(v))):
        return default
    return float(v)


def compute_field_size(
    *,
    r: float,
    v: float,
    a: float,
    base_size: float = 1.0,
    side: str = "LONG",
) -> float:
    """Compute position size multiplier from field dynamics.

    Returns: size multiplier in [0.1, 1.0]
    """
    r = _safe(r)
    v = _safe(v)
    a = _safe(a)
    base = _safe(base_size, 1.0)
    side = str(side or "").upper()

    # Trend factor: velocity aligned with side = larger
    if side == "LONG":
        trend_factor = max(0.2, 1.0 + v * 3.0)  # V > 0 = bullish = larger long
    else:
        trend_factor = max(0.2, 1.0 - v * 3.0)  # V < 0 = bearish = larger short

    # Risk factor: extreme R = smaller (don't chase extremes)
    risk_factor = max(0.3, 1.0 - abs(r) * 0.5)

    # Acceleration penalty: high acceleration = caution (prevent chasing breakouts)
    accel_penalty = max(0.3, 1.0 - abs(a) * 2.0)

    size = base * trend_factor * risk_factor * accel_penalty
    return max(0.1, min(1.0, size))
