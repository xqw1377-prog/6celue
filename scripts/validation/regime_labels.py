#!/usr/bin/env python3
"""
Regime 标签生成器 — 基线归因的基础设施
=====================================
基于 BTC 4H K线 + EMA50/200 + 价格偏离度, 生成 5 档互斥 regime 标签,
再映射回 3 分钟级时间戳, 输出 parquet 供下游交易样本 join.

5 档定义 (优先级从强到弱, 互斥):
  STRONG_BULL : EMA50 > EMA200 且 price > EMA200*(1+8%)
  STRONG_BEAR : EMA50 < EMA200 且 price < EMA200*(1-8%)
  BULL        : EMA50 > EMA200 且 price > EMA200*(1+1%)
  BEAR        : EMA50 < EMA200 且 price < EMA200*(1-1%)
  NEUTRAL     : 其余 (含 EMA 纠缠、价格贴近 EMA200)

设计原则:
  - 时间框架: 4H (80 根 3m). 与 MR 策略持仓周期(数小时~数天)匹配.
  - 标签源: 仅用 BTC (全市场方向锚), 与 alpha_override 口径一致.
  - 无前瞻: EMA[t] 仅用 t 及之前数据; 标签[t] 用 4H bar 收盘后的 EMA,
            该 4H bar 内的所有 3m bar 共享同一标签 (粗粒度前向填充).

用法:
  from scripts.validation.regime_labels import build_regime_labels
  labels_df = build_regime_labels()          # 默认读 btc 2y, 输出 3m 级
  labels_df = build_regime_labels(btc_2y_path="data/btc_futures_3m_2y.parquet")

输出列: timestamp(ms), regime(STR), regime_code(int)
regime_code: 0=NEUTRAL, 1=BULL, 2=STRONG_BULL, -1=BEAR, -2=STRONG_BEAR
"""
from __future__ import annotations

from pathlib import Path

import numpy as np
import polars as pl

ROOT = Path(__file__).resolve().parents[2]  # 6celue_v5/
DATA_DIR = ROOT / "data"
OUT_DIR = DATA_DIR / "regime"
OUT_DIR.mkdir(parents=True, exist_ok=True)

# ── 阈值 (4H 级, 经验证产生数天~数周持续段) ──────────────────────────────
BIAS_STRONG = 0.08   # |price-EMA200|/EMA200 >= 8% 视为强趋势
BIAS_WEAK = 0.01     # >= 1% 视为普通趋势

REGIME_TO_CODE = {
    "NEUTRAL": 0,
    "BULL": 1,
    "STRONG_BULL": 2,
    "BEAR": -1,
    "STRONG_BEAR": -2,
}
CODE_TO_REGIME = {v: k for k, v in REGIME_TO_CODE.items()}

# 强弱聚合, 用于样本不足时降维
REGIME_GROUP = {
    "STRONG_BULL": "TREND_UP",
    "BULL": "TREND_UP",
    "NEUTRAL": "RANGE",
    "BEAR": "TREND_DOWN",
    "STRONG_BEAR": "TREND_DOWN",
}


def _ema(x: np.ndarray, period: int) -> np.ndarray:
    a = 2.0 / (period + 1.0)
    e = np.full(len(x), np.nan)
    if len(x) < period:
        return e
    e[period - 1] = np.mean(x[:period])
    for i in range(period, len(x)):
        e[i] = a * x[i] + (1.0 - a) * e[i - 1]
    return e


def _resample_3m_to_4h(df_3m: pl.DataFrame) -> pl.DataFrame:
    """3m -> 4H: 每 80 根聚合 (4H = 80 * 3m)."""
    n = df_3m.height
    n4 = n // 80
    if n4 == 0:
        raise ValueError(f"3m 数据不足 80 根, 无法聚合 4H: rows={n}")
    trim = n4 * 80
    ts = df_3m["timestamp"].to_numpy()[:trim].reshape(n4, 80)[:, 0]
    o = df_3m["open"].to_numpy()[:trim].reshape(n4, 80)[:, 0]
    h = df_3m["high"].to_numpy()[:trim].reshape(n4, 80).max(axis=1)
    lo = df_3m["low"].to_numpy()[:trim].reshape(n4, 80).min(axis=1)
    c = df_3m["close"].to_numpy()[:trim].reshape(n4, 80)[:, -1]
    v = df_3m["volume"].to_numpy()[:trim].reshape(n4, 80).sum(axis=1)
    return pl.DataFrame({
        "timestamp": ts,
        "open": o, "high": h, "low": lo, "close": c, "volume": v,
    }).sort("timestamp")


def classify_4h_regime(close_4h: np.ndarray) -> np.ndarray:
    """对 4H close 序列打 5 档互斥标签, 返回 regime 字符串数组."""
    e50 = _ema(close_4h, 50)
    e200 = _ema(close_4h, 200)
    label = np.full(len(close_4h), "NEUTRAL", dtype=object)
    valid = ~(np.isnan(e50) | np.isnan(e200))
    price = close_4h[valid]
    bias = (price - e200[valid]) / e200[valid]
    aligned_up = e50[valid] > e200[valid]

    v_label = label[valid]
    v_label[(aligned_up) & (bias > BIAS_STRONG)] = "STRONG_BULL"
    v_label[(~aligned_up) & (bias < -BIAS_STRONG)] = "STRONG_BEAR"
    rest = v_label == "NEUTRAL"
    v_label[rest & (aligned_up) & (bias > BIAS_WEAK)] = "BULL"
    v_label[rest & (~aligned_up) & (bias < -BIAS_WEAK)] = "BEAR"
    label[valid] = v_label
    # 未 warmup 的前段保持 NEUTRAL
    return label


def build_regime_labels(
    btc_2y_path: str | Path = "data/btc_futures_3m_2y.parquet",
    *,
    save: bool = True,
) -> pl.DataFrame:
    """生成 3m 级 regime 标签 DataFrame.

    返回列: timestamp(ms Int64), regime(str), regime_code(int), regime_group(str)
    每根 3m bar 继承其所属 4H bar 收盘后的 regime 标签.
    """
    btc_2y_path = Path(btc_2y_path)
    if not btc_2y_path.is_absolute():
        btc_2y_path = (ROOT / btc_2y_path).resolve() if not btc_2y_path.exists() else btc_2y_path
    df_3m = pl.read_parquet(btc_2y_path).sort("timestamp")

    df_4h = _resample_3m_to_4h(df_3m)
    close_4h = df_4h["close"].to_numpy().astype(float)
    regime_4h = classify_4h_regime(close_4h)
    ts_4h = df_4h["timestamp"].to_numpy()

    # 前向填充: 每个 4H bar 覆盖其后 80 根 3m bar (含自身起点)
    ts_3m = df_3m["timestamp"].to_numpy()
    # 对每根 3m, 找其所属 4H 段: ts_3m >= ts_4h[k] 且 < ts_4h[k]+4h
    # 用 searchsorted 右减1
    idx = np.searchsorted(ts_4h, ts_3m, side="right") - 1
    idx = np.clip(idx, 0, len(regime_4h) - 1)
    regime_3m = regime_4h[idx]

    code = np.array([REGIME_TO_CODE[r] for r in regime_3m], dtype=np.int8)
    group = np.array([REGIME_GROUP[r] for r in regime_3m], dtype=object)

    out = pl.DataFrame({
        "timestamp": ts_3m,
        "regime": regime_3m,
        "regime_code": code,
        "regime_group": group,
    })

    if save:
        out_path = OUT_DIR / "btc_regime_3m.parquet"
        out.write_parquet(out_path)
        print(f"[regime_labels] 已写入 {out_path}  rows={out.height}")
        _print_summary(out)
    return out


def _print_summary(df: pl.DataFrame) -> None:
    g = (
        df.group_by("regime")
        .agg(
            pl.len().alias("bars"),
            (pl.len() / df.height * 100).round(2).alias("pct"),
        )
        .sort("regime")
    )
    print("\n=== Regime 分布 (3m 级, 对齐 BTC 4H) ===")
    for row in g.iter_rows(named=True):
        print(f"  {row['regime']:12s} bars={row['bars']:>8d} ({row['pct']:5.2f}%)")


def load_regime_labels() -> pl.DataFrame:
    """读取已生成的 regime 标签 (若无则重建)."""
    p = OUT_DIR / "btc_regime_3m.parquet"
    if p.exists():
        return pl.read_parquet(p).sort("timestamp")
    return build_regime_labels()


if __name__ == "__main__":
    build_regime_labels()
