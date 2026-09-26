"""Bar 级策略因子（严格无前瞻，与 trader / precompute 对齐）。"""
from __future__ import annotations

import os

import numpy as np
import polars as pl

from engine.backtest import precompute
from engine.physics import SingularityPhysics


def _signal_tier_codes(omega: np.ndarray) -> np.ndarray:
    try:
        s_thr = float(os.environ.get("SIGNAL_TIER_S_OMEGA", "2.0") or 2.0)
        a_thr = float(os.environ.get("SIGNAL_TIER_A_OMEGA", "1.0") or 1.0)
        b_thr = float(os.environ.get("SIGNAL_TIER_B_OMEGA", "0.5") or 0.5)
    except Exception:
        s_thr, a_thr, b_thr = 2.0, 1.0, 0.5
    out = np.zeros(len(omega), dtype=np.int8)
    for i, o in enumerate(omega):
        if np.isnan(o):
            continue
        if o >= s_thr:
            out[i] = 3
        elif o >= a_thr:
            out[i] = 2
        elif o >= b_thr:
            out[i] = 1
    return out


def _trend_bias_codes(c: np.ndarray, ema50: np.ndarray, ema200: np.ndarray, slope: np.ndarray) -> np.ndarray:
    try:
        thr = float(os.environ.get("VPE_REGIME_TREND_SLOPE_PCT", "0.0002") or 0.0002)
    except Exception:
        thr = 0.0002
    out = np.zeros(len(c), dtype=np.int8)
    for i in range(len(c)):
        if np.isnan(ema50[i]) or np.isnan(ema200[i]) or np.isnan(slope[i]):
            continue
        if c[i] > ema50[i] > ema200[i] and slope[i] >= thr:
            out[i] = 1
        elif c[i] < ema50[i] < ema200[i] and slope[i] <= -thr:
            out[i] = -1
    return out


def compute_vpe_ratios(
    c: np.ndarray,
    o: np.ndarray,
    v: np.ndarray,
    *,
    window: int = 480,
) -> tuple[np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray, np.ndarray]:
    """与 trader.py 一致：24h 滚动 turnover / displacement / efficiency 比值。"""
    n = len(c)
    turnover = v * c
    disp = np.abs(c - o)
    eff = np.full(n, np.nan)
    for i in range(n):
        if turnover[i] > 0:
            eff[i] = disp[i] / turnover[i]

    v_ratio = np.full(n, np.nan)
    k_ratio = np.full(n, np.nan)
    e_ratio = np.full(n, np.nan)
    turn_cs = np.cumsum(turnover)
    disp_cs = np.cumsum(disp)
    eff_cs = np.cumsum(np.nan_to_num(eff, nan=0.0))
    eff_cnt = np.cumsum(~np.isnan(eff)).astype(np.int64)

    for i in range(window, n):
        t_prev = (turn_cs[i - 1] - (turn_cs[i - window - 1] if i - window - 1 >= 0 else 0.0)) / window
        d_prev = (disp_cs[i - 1] - (disp_cs[i - window - 1] if i - window - 1 >= 0 else 0.0)) / window
        e_start = i - window
        e_cnt = eff_cnt[i - 1] - (eff_cnt[e_start - 1] if e_start > 0 else 0)
        e_sum = eff_cs[i - 1] - (eff_cs[e_start - 1] if e_start > 0 else 0.0)
        e_prev = (e_sum / e_cnt) if e_cnt > 0 else np.nan

        if t_prev > 0:
            v_ratio[i] = turnover[i] / t_prev
        if d_prev > 0:
            k_ratio[i] = disp[i] / d_prev
        if e_prev > 0 and not np.isnan(eff[i]):
            e_ratio[i] = eff[i] / e_prev

    turnover_ratio_20 = np.full(n, np.nan)
    turn_cs20 = np.cumsum(turnover)
    for i in range(20, n):
        base = (turn_cs20[i - 1] - (turn_cs20[i - 21] if i - 21 >= 0 else 0.0)) / 20.0
        if base > 0:
            turnover_ratio_20[i] = turnover[i] / base

    return v_ratio, k_ratio, e_ratio, turnover, turnover_ratio_20, eff


def build_feature_arrays(df: pl.DataFrame) -> dict[str, np.ndarray]:
    """从 OHLCV 计算全部无前瞻因子数组。"""
    phys = SingularityPhysics(window_size=480).enrich(df)
    kappa_raw = phys["kappa"].to_list()
    kappa = np.array([float(x) if x is not None else np.nan for x in kappa_raw], dtype=np.float64)

    pc = precompute(df)
    c, h, lo, o, v = pc["c"], pc["h"], pc["lo"], pc["o"], pc["v"]
    v_ratio, k_ratio, e_ratio, turnover, turnover_ratio_20, eff = compute_vpe_ratios(c, o, v)
    disp = np.abs(c - o)

    atr = pc["atr"]
    atr_pct = np.full(len(c), np.nan)
    for i in range(len(c)):
        if not np.isnan(atr[i]) and c[i] > 0:
            atr_pct[i] = atr[i] / c[i]

    close_vs_ema50 = np.full(len(c), np.nan)
    close_vs_ema200 = np.full(len(c), np.nan)
    ema50, ema200 = pc["ema50"], pc["ema200"]
    for i in range(len(c)):
        if not np.isnan(ema50[i]) and ema50[i] > 0:
            close_vs_ema50[i] = (c[i] - ema50[i]) / ema50[i]
        if not np.isnan(ema200[i]) and ema200[i] > 0:
            close_vs_ema200[i] = (c[i] - ema200[i]) / ema200[i]

    ts = df["timestamp"].to_numpy().astype(np.int64)

    return {
        "timestamp": ts,
        "open": o,
        "high": h,
        "low": lo,
        "close": c,
        "volume": v,
        "kappa": kappa,
        "omega": pc["omega"],
        "kappa_mom5": pc["kappa_mom5"],
        "v_ratio": v_ratio,
        "k_ratio": k_ratio,
        "e_ratio": e_ratio,
        "vol_ratio": pc["vol_ratio"],
        "turnover_ratio_20": turnover_ratio_20,
        "displacement": disp,
        "efficiency": eff,
        "h_max_4h": pc["h_max_4h"],
        "l_min_4h": pc["l_min_4h"],
        "is_event": pc["is_event"].astype(np.int8),
        "adx": pc["adx"],
        "pdi": pc["pdi"],
        "mdi": pc["mdi"],
        "ema50": ema50,
        "ema200": ema200,
        "ema200_slope_pct": pc["ema200_slope_pct"],
        "regime_state": pc["regime_state"],
        "atr": atr,
        "atr_pct": atr_pct,
        "signal_tier_code": _signal_tier_codes(pc["omega"]),
        "trend_bias_code": _trend_bias_codes(c, ema50, ema200, pc["ema200_slope_pct"]),
        "close_vs_ema50_pct": close_vs_ema50,
        "close_vs_ema200_pct": close_vs_ema200,
    }
