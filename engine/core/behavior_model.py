"""Symbol Behavior Model - Per-coin behavioral profiling and clustering.

Computes behavioral features from historical trades and classifies
coins into TREND / CHOP / HYBRID for DESE parameter assignment.
"""
from __future__ import annotations

import json
import numpy as np
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[2]


def compute_behavior_features(
    H: np.ndarray,
    L: np.ndarray,
    C: np.ndarray,
    O: np.ndarray,
    atr: np.ndarray,
    entry_bars: np.ndarray,
    exit_bars: np.ndarray,
    prs: np.ndarray,
    sides: np.ndarray,
    start_ms: int,
    end_ms: int,
    ts_arr: np.ndarray,
) -> dict[str, float]:
    """Compute behavioral features for a coin from backtest data.

    Returns dict with:
    - volatility: mean ATR as % of price
    - trend_strength: how much winners extend beyond 1R
    - chop_ratio: how often price oscillates around entry
    - false_breakout_rate: signals that immediately reverse
    - mfe_mae_ratio: max favorable / max adverse excursion ratio
    """
    mask = (ts_arr[exit_bars] >= start_ms) & (ts_arr[exit_bars] < end_ms)
    prs_w = prs[mask]
    n = len(prs_w)
    if n < 5:
        return {"volatility": 0, "trend_strength": 0, "chop_ratio": 0,
                "false_breakout_rate": 0, "mfe_mae_ratio": 0}

    # Volatility: mean ATR / price
    valid_atr = atr[atr > 0]
    valid_c = C[:len(atr)][atr > 0] if len(valid_atr) > 0 else np.array([1.0])
    volatility = float(np.mean(valid_atr / np.maximum(valid_c, 1e-8))) if len(valid_atr) > 0 else 0

    # Trend strength: avg R of winners
    winners = prs_w[prs_w > 0]
    trend_strength = float(np.mean(winners)) if len(winners) > 0 else 0

    # Chop ratio: trades with |pnl| < 0.1R
    chop_count = int(np.sum(np.abs(prs_w) < 0.1))
    chop_ratio = chop_count / n if n > 0 else 0

    # False breakout rate: trades that lose immediately (pnl < -0.5R)
    false_count = int(np.sum(prs_w < -0.5))
    false_breakout_rate = false_count / n if n > 0 else 0

    # MFE/MAE ratio (approximate from prs distribution)
    losers = prs_w[prs_w < 0]
    avg_win = float(np.mean(winners)) if len(winners) > 0 else 0
    avg_loss = abs(float(np.mean(losers))) if len(losers) > 0 else 1.0
    mfe_mae_ratio = avg_win / avg_loss if avg_loss > 0 else 0

    return {
        "volatility": round(volatility, 6),
        "trend_strength": round(trend_strength, 4),
        "chop_ratio": round(chop_ratio, 4),
        "false_breakout_rate": round(false_breakout_rate, 4),
        "mfe_mae_ratio": round(mfe_mae_ratio, 4),
    }


def classify_from_features(features: dict[str, float]) -> str:
    """Classify coin into TREND / CHOP / HYBRID from behavioral features.

    Rules:
    - TREND: trend_strength > 0.25 AND mfe_mae_ratio > 1.5
    - CHOP: chop_ratio > 0.3 OR false_breakout_rate > 0.3
    - HYBRID: everything else
    """
    ts = features.get("trend_strength", 0)
    mr = features.get("mfe_mae_ratio", 0)
    cr = features.get("chop_ratio", 0)
    fbr = features.get("false_breakout_rate", 0)

    if ts > 0.25 and mr > 1.5:
        return "TREND"
    if cr > 0.3 or fbr > 0.3:
        return "CHOP"
    return "HYBRID"


# Cluster → DESE k mapping
CLUSTER_DESE_K = {
    "TREND": 0.35,
    "CHOP": 0.18,
    "HYBRID": 0.25,
}

# Cluster → State thresholds (early_to_trend, trend_to_protect)
CLUSTER_STATE_THRESHOLDS = {
    "TREND": (1.1, 2.3),
    "CHOP": (0.6, 1.5),
    "HYBRID": (1.0, 2.0),
}

# Cluster → Trailing step multiplier
CLUSTER_TRAIL_MULT = {
    "TREND": 0.8,   # looser trailing for trends
    "CHOP": 1.2,    # tighter trailing for chop
    "HYBRID": 1.0,
}


def generate_execution_policy(
    symbol: str,
    features: dict[str, float],
    base_params: dict[str, Any],
) -> dict[str, Any]:
    """Generate execution policy from behavioral features.

    Returns:
        {cluster, dese_k, state1_threshold, state2_threshold,
         trailing_step, atr_sl, ...}
    """
    cluster = classify_from_features(features)
    dese_k = CLUSTER_DESE_K[cluster]
    s1, s2 = CLUSTER_STATE_THRESHOLDS[cluster]
    trail_mult = CLUSTER_TRAIL_MULT[cluster]

    base_trail = float(base_params.get("trailing_step", 0.2) or 0.2)
    base_atr = float(base_params.get("atr_sl_multiplier", 15.0) or 15.0)

    return {
        "symbol": symbol,
        "cluster": cluster,
        "features": features,
        "dese_k": dese_k,
        "state1_threshold": s1,
        "state2_threshold": s2,
        "trailing_step": round(base_trail * trail_mult, 4),
        "atr_sl_multiplier": base_atr,
        "max_rr": float(base_params.get("max_rr", 3.5) or 3.5),
        "max_hold_bars": int(base_params.get("max_hold_bars", 960) or 960),
        "cooldown_bars": int(base_params.get("cooldown_bars", 40) or 40),
    }
