"""Funding fee helpers for backtest / portfolio replay."""

from __future__ import annotations

import os

# 3m bars per 8h funding settlement
BARS_PER_8H_3M = 160


def funding_enabled() -> bool:
    return str(os.environ.get("V5_BACKTEST_FUNDING_ENABLE", "1") or "1").strip().lower() in {
        "1", "true", "yes", "y", "on",
    }


def funding_rate_8h() -> float:
    if not funding_enabled():
        return 0.0
    try:
        return float(os.environ.get("V5_BACKTEST_FUNDING_RATE_8H", "0.0001") or 0.0001)
    except (TypeError, ValueError):
        return 0.0001


def funding_interval_bars() -> int:
    try:
        return max(0, int(float(os.environ.get("V5_BACKTEST_FUNDING_INTERVAL_BARS", str(BARS_PER_8H_3M)) or BARS_PER_8H_3M)))
    except (TypeError, ValueError):
        return BARS_PER_8H_3M


def funding_settlements_during_hold(hold_bars: int, interval: int | None = None) -> int:
    iv = int(interval if interval is not None else funding_interval_bars())
    hb = int(hold_bars or 0)
    if hb <= 1 or iv <= 0:
        return 0
    return max(0, (hb - 1) // iv)


def funding_r_penalty(
    *,
    hold_bars: int,
    entry_price: float,
    risk_sd: float,
    side_long: bool,
    rate_8h: float | None = None,
    interval: int | None = None,
) -> float:
    """Approximate funding drag in R-multiples (long pays when rate>0)."""
    rate = float(funding_rate_8h() if rate_8h is None else rate_8h)
    if rate <= 0.0:
        return 0.0
    n = funding_settlements_during_hold(hold_bars, interval)
    if n <= 0:
        return 0.0
    sd = max(float(risk_sd or 0.0), 1e-12)
    ep = max(float(entry_price or 0.0), 1e-12)
    per_settlement_r = rate * ep / sd
    total = per_settlement_r * n
    return total if side_long else -total
