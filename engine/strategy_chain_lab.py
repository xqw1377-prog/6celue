from __future__ import annotations

from typing import Any

import numpy as np

from engine.trader import V4LiveTrader


def coerce_float(v: Any, default: float = 0.0) -> float:
    try:
        x = float(v)
        if np.isnan(x) or np.isinf(x):
            return float(default)
        return float(x)
    except Exception:
        return float(default)


def open_trend_alignment(side: str, symbol_bias: str) -> str:
    s = str(side or "").upper()
    b = str(symbol_bias or "").upper()
    if not s or not b:
        return "neutral_or_unknown"
    bullish = {"BULLISH", "STRONG_BULLISH"}
    bearish = {"BEARISH", "STRONG_BEARISH"}
    if (s == "LONG" and b in bullish) or (s == "SHORT" and b in bearish):
        return "trend_follow"
    if (s == "LONG" and b in bearish) or (s == "SHORT" and b in bullish):
        return "countertrend"
    return "neutral_or_unknown"


def lab_trend_bias(ema50: float, ema200: float, ema200_slope_pct: float) -> str:
    e50 = coerce_float(ema50, 0.0)
    e200 = coerce_float(ema200, 0.0)
    slope = coerce_float(ema200_slope_pct, 0.0)
    if e50 <= 0 or e200 <= 0:
        return "NEUTRAL"
    if e50 > e200 and slope >= 0:
        return "BULLISH"
    if e50 < e200 and slope <= 0:
        return "BEARISH"
    return "NEUTRAL"


def lab_trend_alignment(side: str, trend_bias_lab: str) -> str:
    s = str(side or "").upper()
    b = str(trend_bias_lab or "").upper()
    if s == "LONG" and b == "BULLISH":
        return "trend_follow"
    if s == "SHORT" and b == "BEARISH":
        return "trend_follow"
    if s == "LONG" and b == "BEARISH":
        return "countertrend"
    if s == "SHORT" and b == "BULLISH":
        return "countertrend"
    return "neutral_or_unknown"


def collect_open_factors(trader: V4LiveTrader, side_s: str, tier: str, omega: float, entry_px: float, ts_ms: int) -> dict[str, Any]:
    bias = str(getattr(trader, "get_symbol_bias", lambda: "")() or "")
    e50 = coerce_float(getattr(trader, "_ema_50", 0.0), 0.0)
    e200 = coerce_float(getattr(trader, "_ema_200", 0.0), 0.0)
    slope = coerce_float(getattr(trader, "_ema200_slope_pct", 0.0), 0.0)
    bias_lab = lab_trend_bias(e50, e200, slope)
    return {
        "open_ts_ms": int(ts_ms),
        "open_side": str(side_s),
        "open_tier": str(tier),
        "open_omega": coerce_float(omega, 0.0),
        "open_entry_price": coerce_float(entry_px, 0.0),
        "signal_bias": bias,
        "trend_alignment": open_trend_alignment(side_s, bias),
        "open_v_ratio": coerce_float(getattr(trader, "_cur_v_ratio", 0.0), 0.0),
        "open_k_ratio": coerce_float(getattr(trader, "_cur_k_ratio", 0.0), 0.0),
        "open_e_ratio": coerce_float(getattr(trader, "_cur_e_ratio", 0.0), 0.0),
        "open_vol_ratio": coerce_float(getattr(trader, "_cur_vol_ratio", 0.0), 0.0),
        "open_kappa_mom5": coerce_float(getattr(trader, "_cur_kappa_mom5", 0.0), 0.0),
        "open_atr": coerce_float(getattr(trader, "_cur_atr", 0.0), 0.0),
        "open_adx": coerce_float(getattr(trader, "_cur_adx", 0.0), 0.0),
        "open_pdi": coerce_float(getattr(trader, "_cur_pdi", 0.0), 0.0),
        "open_mdi": coerce_float(getattr(trader, "_cur_mdi", 0.0), 0.0),
        "open_ema50": e50,
        "open_ema200": e200,
        "open_ema200_slope_pct": slope,
        "trend_bias_lab": bias_lab,
        "trend_alignment_lab": lab_trend_alignment(side_s, bias_lab),
        "open_h_max_4h": coerce_float(getattr(trader, "_cur_h_max_4h", 0.0), 0.0),
        "open_l_min_4h": coerce_float(getattr(trader, "_cur_l_min_4h", 0.0), 0.0),
        "open_is_event": bool(getattr(trader, "_cur_is_event", False)),
        "open_vpe_decision": str(getattr(trader, "_last_vpe_decision", "") or ""),
        "open_regime_score": coerce_float(getattr(trader, "_cur_regime_score", 0.0), 0.0),
        "open_regime_velocity": coerce_float(getattr(trader, "_cur_regime_velocity", 0.0), 0.0),
        "open_regime_acceleration": coerce_float(getattr(trader, "_cur_regime_volatility", 0.0), 0.0),
    }

