"""上帝视角前瞻标签 — 仅用于离线因子库，禁止进入 live/replay 决策路径。"""
from __future__ import annotations

import numpy as np

from engine.kline_factor_library.constants import GOD_HORIZONS


def _forward_extrema(h: np.ndarray, lo: np.ndarray, horizon: int) -> tuple[np.ndarray, np.ndarray]:
    n = len(h)
    fmax = np.full(n, np.nan)
    fmin = np.full(n, np.nan)
    for i in range(n - horizon):
        fmax[i] = float(np.max(h[i + 1 : i + 1 + horizon]))
        fmin[i] = float(np.min(lo[i + 1 : i + 1 + horizon]))
    return fmax, fmin


def _path_hit_long_stop_target(
    c: np.ndarray,
    h: np.ndarray,
    lo: np.ndarray,
    atr: np.ndarray,
    horizon: int,
    *,
    stop_mult: float,
    target_mult: float,
) -> tuple[np.ndarray, np.ndarray]:
    """多仓：先触 1ATR 止损还是 2ATR 止盈（在 horizon 内）。"""
    n = len(c)
    hit_stop = np.zeros(n, dtype=np.int8)
    hit_target = np.zeros(n, dtype=np.int8)
    for i in range(n - horizon):
        if np.isnan(atr[i]) or atr[i] <= 0 or c[i] <= 0:
            continue
        entry = float(c[i])
        stop_px = entry - stop_mult * float(atr[i])
        target_px = entry + target_mult * float(atr[i])
        stopped = False
        targeted = False
        for j in range(i + 1, i + 1 + horizon):
            if lo[j] <= stop_px:
                stopped = True
                break
            if h[j] >= target_px:
                targeted = True
                break
        hit_stop[i] = 1 if stopped else 0
        hit_target[i] = 1 if targeted else 0
    return hit_stop, hit_target


def _path_hit_short_stop_target(
    c: np.ndarray,
    h: np.ndarray,
    lo: np.ndarray,
    atr: np.ndarray,
    horizon: int,
    *,
    stop_mult: float,
    target_mult: float,
) -> tuple[np.ndarray, np.ndarray]:
    n = len(c)
    hit_stop = np.zeros(n, dtype=np.int8)
    hit_target = np.zeros(n, dtype=np.int8)
    for i in range(n - horizon):
        if np.isnan(atr[i]) or atr[i] <= 0 or c[i] <= 0:
            continue
        entry = float(c[i])
        stop_px = entry + stop_mult * float(atr[i])
        target_px = entry - target_mult * float(atr[i])
        stopped = False
        targeted = False
        for j in range(i + 1, i + 1 + horizon):
            if h[j] >= stop_px:
                stopped = True
                break
            if lo[j] <= target_px:
                targeted = True
                break
        hit_stop[i] = 1 if stopped else 0
        hit_target[i] = 1 if targeted else 0
    return hit_stop, hit_target


def build_god_label_arrays(
    c: np.ndarray,
    h: np.ndarray,
    lo: np.ndarray,
    atr: np.ndarray,
    *,
    horizons: tuple[int, ...] = GOD_HORIZONS,
    trend_thr: float = 0.002,
) -> dict[str, np.ndarray]:
    """生成多窗口上帝视角标签列。"""
    n = len(c)
    out: dict[str, np.ndarray] = {}

    for hz in horizons:
        suffix = str(hz)
        fwd_ret = np.full(n, np.nan)
        fmax, fmin = _forward_extrema(h, lo, hz)
        for i in range(n - hz):
            if c[i] > 0:
                fwd_ret[i] = (c[i + hz] - c[i]) / c[i]

        fwd_high_pct = np.full(n, np.nan)
        fwd_low_pct = np.full(n, np.nan)
        mfe_long = np.full(n, np.nan)
        mae_long = np.full(n, np.nan)
        mfe_short = np.full(n, np.nan)
        mae_short = np.full(n, np.nan)
        oracle_side = np.zeros(n, dtype=np.int8)
        oracle_edge = np.full(n, np.nan)
        label_trend = np.zeros(n, dtype=np.int8)

        for i in range(n - hz):
            if c[i] <= 0:
                continue
            entry = float(c[i])
            hi = float(fmax[i]) if not np.isnan(fmax[i]) else entry
            lo_i = float(fmin[i]) if not np.isnan(fmin[i]) else entry
            fwd_high_pct[i] = (hi - entry) / entry
            fwd_low_pct[i] = (lo_i - entry) / entry
            mfe_long[i] = fwd_high_pct[i]
            mae_long[i] = fwd_low_pct[i]
            mfe_short[i] = (entry - lo_i) / entry
            mae_short[i] = (hi - entry) / entry

            if mfe_long[i] > mfe_short[i] + 1e-9:
                oracle_side[i] = 1
                oracle_edge[i] = mfe_long[i] - mae_long[i]
            elif mfe_short[i] > mfe_long[i] + 1e-9:
                oracle_side[i] = -1
                oracle_edge[i] = mfe_short[i] - mae_short[i]
            else:
                oracle_side[i] = 0
                oracle_edge[i] = 0.0

            if not np.isnan(fwd_ret[i]):
                if fwd_ret[i] >= trend_thr:
                    label_trend[i] = 1
                elif fwd_ret[i] <= -trend_thr:
                    label_trend[i] = -1

        long_stop, long_tgt = _path_hit_long_stop_target(c, h, lo, atr, hz, stop_mult=1.0, target_mult=2.0)
        short_stop, short_tgt = _path_hit_short_stop_target(c, h, lo, atr, hz, stop_mult=1.0, target_mult=2.0)

        out[f"fwd_ret_{suffix}"] = fwd_ret
        out[f"fwd_high_pct_{suffix}"] = fwd_high_pct
        out[f"fwd_low_pct_{suffix}"] = fwd_low_pct
        out[f"mfe_long_{suffix}"] = mfe_long
        out[f"mae_long_{suffix}"] = mae_long
        out[f"mfe_short_{suffix}"] = mfe_short
        out[f"mae_short_{suffix}"] = mae_short
        out[f"oracle_side_{suffix}"] = oracle_side
        out[f"oracle_edge_{suffix}"] = oracle_edge
        out[f"label_trend_{suffix}"] = label_trend
        out[f"long_hit_1atr_stop_{suffix}"] = long_stop
        out[f"long_hit_2atr_target_{suffix}"] = long_tgt
        out[f"short_hit_1atr_stop_{suffix}"] = short_stop
        out[f"short_hit_2atr_target_{suffix}"] = short_tgt

    return out
