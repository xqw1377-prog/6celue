"""因子库常量：路径、前瞻窗口、列分组。"""
from __future__ import annotations

from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]

LIBRARY_VERSION = "1.0.0"

# 3m K 线：20≈1h, 80≈4h, 240≈12h, 480≈24h
GOD_HORIZONS = (20, 80, 240, 480)

# 增量回算时向前多取的 bar 数（覆盖 24h 滚动 + 480 前瞻标签）
DEFAULT_LOOKBACK_BARS = 5760

FACTOR_DATA_DIR = ROOT / "data" / "factor_library"
OUTPUT_DIR = ROOT / "outputs" / "kline_factor_library"

FEATURE_COLUMNS = [
    "timestamp",
    "coin",
    "symbol",
    "open",
    "high",
    "low",
    "close",
    "volume",
    "kappa",
    "omega",
    "kappa_mom5",
    "v_ratio",
    "k_ratio",
    "e_ratio",
    "vol_ratio",
    "turnover_ratio_20",
    "displacement",
    "efficiency",
    "h_max_4h",
    "l_min_4h",
    "is_event",
    "adx",
    "pdi",
    "mdi",
    "ema50",
    "ema200",
    "ema200_slope_pct",
    "regime_state",
    "atr",
    "atr_pct",
    "signal_tier_code",
    "trend_bias_code",
    "close_vs_ema50_pct",
    "close_vs_ema200_pct",
]

GOD_LABEL_PREFIXES = (
    "fwd_ret",
    "fwd_high_pct",
    "fwd_low_pct",
    "mfe_long",
    "mae_long",
    "mfe_short",
    "mae_short",
    "oracle_side",
    "oracle_edge",
    "label_trend",
    "long_hit_1atr_stop",
    "long_hit_2atr_target",
    "short_hit_1atr_stop",
    "short_hit_2atr_target",
)
