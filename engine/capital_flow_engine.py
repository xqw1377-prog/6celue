"""Capital Flow Engine — Dynamic capital allocation based on market regime.

Instead of equal allocation across 23 coins, capital flows to the best
market structure:
    STRONG_TREND → 1.5x weight (放大趋势收益)
    RANGE        → 1.0x weight (标准均值回归)
    TRANSITION   → 0.6x weight (降权防御)

Core principle: capital follows market structure, not fixed allocation.
"""
from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any


def _safe(v: float, default: float = 0.0) -> float:
    if v is None or (isinstance(v, float) and (math.isnan(v) or math.isinf(v))):
        return default
    return float(v)


# Regime weight multipliers
REGIME_WEIGHTS = {
    "STRONG_UPTREND": 1.5,
    "STRONG_DOWNTREND": 1.5,
    "RANGE": 1.0,
    "TRANSITION": 0.6,
}


@dataclass
class SymbolAllocation:
    symbol: str
    regime: str
    regime_weight: float
    survival_score: float
    combined_score: float
    target_weight: float
    leverage_mult: float


def compute_capital_flow(
    symbols: dict[str, dict[str, Any]],
    regime_map: dict[str, str],
    *,
    cash_buffer: float = 0.1,
    max_weight: float = 0.25,
    min_weight: float = 0.01,
) -> dict[str, Any]:
    """Compute capital allocation based on regime and survival score.

    Args:
        symbols: {symbol: {survival_score, mode, leverage_mult, ...}}
        regime_map: {symbol: regime_str}
        cash_buffer: fraction of capital to keep as cash
        max_weight: max weight per symbol
        min_weight: min weight per symbol (if enabled)

    Returns:
        {
            "allocations": {symbol: SymbolAllocation},
            "total_weight": float,
            "cash_weight": float,
            "summary": {...}
        }
    """
    allocations = {}
    total_score = 0.0

    for sym, data in symbols.items():
        mode = str(data.get("mode", "OBSERVE") or "OBSERVE").upper()
        if mode == "OBSERVE":
            continue

        regime = regime_map.get(sym, "RANGE")
        regime_weight = REGIME_WEIGHTS.get(regime, 1.0)
        survival_score = _safe(data.get("survival_score", data.get("metrics", {}).get("survival_score")))

        # Combined score = survival_score * regime_weight
        combined_score = survival_score * regime_weight
        total_score += combined_score

        allocations[sym] = {
            "symbol": sym,
            "regime": regime,
            "regime_weight": regime_weight,
            "survival_score": round(survival_score, 4),
            "combined_score": round(combined_score, 4),
            "target_weight": 0.0,  # filled below
            "leverage_mult": _safe(data.get("leverage_mult", 0.3)),
            "mode": mode,
        }

    # Normalize weights
    available = 1.0 - cash_buffer
    if total_score > 0:
        for sym, alloc in allocations.items():
            raw_weight = (alloc["combined_score"] / total_score) * available
            alloc["target_weight"] = max(min_weight, min(max_weight, round(raw_weight, 6)))
    else:
        # Equal weight if no scores
        n = len(allocations)
        if n > 0:
            equal_w = available / n
            for alloc in allocations.values():
                alloc["target_weight"] = round(equal_w, 6)

    # Re-normalize after clamping
    actual_sum = sum(a["target_weight"] for a in allocations.values())
    if actual_sum > 0 and abs(actual_sum - available) > 0.001:
        scale = available / actual_sum
        for alloc in allocations.values():
            alloc["target_weight"] = round(alloc["target_weight"] * scale, 6)

    enabled = [s for s, a in allocations.items() if a["mode"] != "OBSERVE"]
    strong_trend = [s for s, a in allocations.items() if a["regime"] in ("STRONG_UPTREND", "STRONG_DOWNTREND")]
    range_coins = [s for s, a in allocations.items() if a["regime"] == "RANGE"]
    transition = [s for s, a in allocations.items() if a["regime"] == "TRANSITION"]

    return {
        "version": "capital_flow_v1",
        "cash_buffer": cash_buffer,
        "total_weight": round(sum(a["target_weight"] for a in allocations.values()), 6),
        "allocations": allocations,
        "summary": {
            "enabled_count": len(enabled),
            "strong_trend_count": len(strong_trend),
            "range_count": len(range_coins),
            "transition_count": len(transition),
        },
    }
