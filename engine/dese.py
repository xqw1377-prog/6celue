"""DESE - Deviation Early Stop Engine with Trade State Machine.

Exit trades early when price path deviates from expected mean-reversion,
with state-based DESE/Trailing fusion to prevent conflicts.
"""
from __future__ import annotations

import numpy as np


# ─── Thresholds (ATR-normalized) ───
DESE_THRESHOLDS = {
    "trend": 0.6,
    "meme": 0.35,
    "default": 0.5,
}
TREND_COINS = {"BTC", "BTCUSDT", "SOL", "SOLUSDT", "ETH", "ETHUSDT", "BNB", "BNBUSDT"}
MEME_COINS = {"DOGE", "DOGEUSDT", "PEPE", "PEPEUSDT"}


def get_threshold(coin: str) -> float:
    c = coin.upper().strip()
    if c in TREND_COINS:
        return DESE_THRESHOLDS["trend"]
    if c in MEME_COINS:
        return DESE_THRESHOLDS["meme"]
    return DESE_THRESHOLDS["default"]


# ─── Trade State Machine ───
class TradeState:
    EARLY = 0       # pnl_R < 1: DESE active, trailing OFF
    TRENDING = 1    # pnl_R >= 1: DESE relaxed, trailing LIGHT
    PROTECTED = 2   # pnl_R >= 2: DESE disabled, trailing AGGRESSIVE


def get_trade_state(best_r: float, trail_step: float) -> int:
    if best_r >= 2.0:
        return TradeState.PROTECTED
    if best_r >= 1.0:
        return TradeState.TRENDING
    return TradeState.EARLY


def get_dese_threshold_for_state(base_threshold: float, state: int) -> float:
    """Return effective DESE threshold based on trade state."""
    if state == TradeState.PROTECTED:
        return 999.0  # effectively disabled
    if state == TradeState.TRENDING:
        return base_threshold * 1.2  # relaxed
    return base_threshold  # EARLY: full sensitivity


# ─── Expected Path Computation ───
def precompute_expected_path(
    H: np.ndarray,
    L: np.ndarray,
    C: np.ndarray,
    O: np.ndarray,
    h_max: np.ndarray,
    l_min: np.ndarray,
    edge_thr: float,
    side: int,
    max_bars: int = 60,
) -> np.ndarray:
    """Compute average return path after historical edge-touch entries.

    Returns array of length max_bars: expected return at each bar after entry.
    """
    n = len(C)
    paths = []

    for i in range(300, n - max_bars):
        if O[i] <= 0 or h_max[i] <= 0 or l_min[i] <= 0:
            continue
        close_i = C[i]
        dist_high = (h_max[i] - close_i) / h_max[i]
        dist_low = (close_i - l_min[i]) / l_min[i]

        is_edge = (side == 0 and dist_low <= edge_thr) or (side == 1 and dist_high <= edge_thr)
        if not is_edge:
            continue

        ep = O[i]
        path = []
        for t in range(max_bars):
            if side == 0:
                path.append((C[i + t] - ep) / ep)
            else:
                path.append((ep - C[i + t]) / ep)
        if len(path) >= max_bars:
            paths.append(path)

    if len(paths) < 10:
        return np.zeros(max_bars)

    avg = np.mean(paths, axis=0)
    # Smooth
    try:
        from scipy.ndimage import uniform_filter1d
        avg = uniform_filter1d(avg, size=5)
    except Exception:
        pass
    return avg
