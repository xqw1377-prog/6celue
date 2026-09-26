"""Market Direction Guard — 基于 BTC + 24币广度判断大盘方向。

逻辑极简：
1. BTC EMA50 > EMA200 → 大盘偏多
2. 24币 80%+ 上涨 → 强多
3. 24币 80%+ 下跌 → 强空

强多时：
- 做空门槛 ×2.0（逆势更难）
- 做多门槛 ×0.7（顺势更容易）
- 优先选滞涨币（涨幅低于均值的）

强空时：
- 做多门槛 ×2.0（逆势更难）
- 做空门槛 ×0.7（顺势更容易）
- 优先选滞跌币（跌幅低于均值的）
"""
from __future__ import annotations

import math
from dataclasses import dataclass


def _safe(v: float, default: float = 0.0) -> float:
    if v is None or (isinstance(v, float) and (math.isnan(v) or math.isinf(v))):
        return default
    return float(v)


@dataclass
class MarketDirection:
    btc_direction: str     # BULLISH / BEARISH / NEUTRAL
    breadth_up_ratio: float  # 0-1
    breadth_mode: str      # STRONG_BULL / STRONG_BEAR / MODERATE_BULL / MODERATE_BEAR / MIXED
    # 逆势门槛倍数
    countertrend_omega_mult: float = 1.0  # >1 = 更难开仓
    # 顺势门槛倍数
    trend_follow_omega_mult: float = 1.0  # <1 = 更容易开仓
    # 是否强趋势
    is_strong_trend: bool = False


def classify_market_direction(
    *,
    btc_ema50: float,
    btc_ema200: float,
    breadth_up_ratio: float,
    strong_threshold: float = 0.80,
    weak_threshold: float = 0.20,
    strong_countertrend_mult: float = 2.0,    # 强趋势时逆势门槛翻倍
    strong_trend_follow_mult: float = 0.7,    # 强趋势时顺势门槛降低30%
    moderate_countertrend_mult: float = 1.3,
    moderate_trend_follow_mult: float = 0.85,
) -> MarketDirection:
    """判断大盘方向 + 计算逆势/顺势门槛倍数。

    核心逻辑：
    - 80%+ 币上涨 = 强多 → 做空门槛 ×2.0, 做多门槛 ×0.7
    - 20%- 币上涨 = 强空 → 做多门槛 ×2.0, 做空门槛 ×0.7
    - 中间区域 = 震荡 → 门槛微调
    """
    e50 = _safe(btc_ema50)
    e200 = _safe(btc_ema200)
    up_ratio = _safe(breadth_up_ratio)

    # BTC 方向
    if e50 > e200:
        btc_dir = "BULLISH"
    elif e50 < e200:
        btc_dir = "BEARISH"
    else:
        btc_dir = "NEUTRAL"

    # 广度模式
    if up_ratio >= strong_threshold:
        breadth_mode = "STRONG_BULL"
    elif up_ratio <= weak_threshold:
        breadth_mode = "STRONG_BEAR"
    elif up_ratio > 0.6:
        breadth_mode = "MODERATE_BULL"
    elif up_ratio < 0.4:
        breadth_mode = "MODERATE_BEAR"
    else:
        breadth_mode = "MIXED"

    # 门槛倍数
    ct_mult = 1.0   # 逆势
    tf_mult = 1.0    # 顺势
    is_strong = False

    if breadth_mode == "STRONG_BULL":
        ct_mult = strong_countertrend_mult    # 做空门槛 ×2.0
        tf_mult = strong_trend_follow_mult    # 做多门槛 ×0.7
        is_strong = True
    elif breadth_mode == "STRONG_BEAR":
        ct_mult = strong_countertrend_mult    # 做多门槛 ×2.0
        tf_mult = strong_trend_follow_mult    # 做空门槛 ×0.7
        is_strong = True
    elif breadth_mode == "MODERATE_BULL":
        ct_mult = moderate_countertrend_mult
        tf_mult = moderate_trend_follow_mult
    elif breadth_mode == "MODERATE_BEAR":
        ct_mult = moderate_countertrend_mult
        tf_mult = moderate_trend_follow_mult

    # BTC 方向与广度一致时加强
    if btc_dir == "BULLISH" and breadth_mode in ("STRONG_BULL", "MODERATE_BULL"):
        ct_mult = min(ct_mult * 1.2, 3.0)
        tf_mult = max(tf_mult * 0.9, 0.5)
    elif btc_dir == "BEARISH" and breadth_mode in ("STRONG_BEAR", "MODERATE_BEAR"):
        ct_mult = min(ct_mult * 1.2, 3.0)
        tf_mult = max(tf_mult * 0.9, 0.5)

    return MarketDirection(
        btc_direction=btc_dir,
        breadth_up_ratio=up_ratio,
        breadth_mode=breadth_mode,
        countertrend_omega_mult=round(ct_mult, 2),
        trend_follow_omega_mult=round(tf_mult, 2),
        is_strong_trend=is_strong,
    )


def get_omega_mult(
    direction: MarketDirection,
    side: str,
) -> float:
    """根据大盘方向和开仓方向，返回 omega 门槛倍数。

    逆势 → 高倍数（更难开仓）
    顺势 → 低倍数（更容易开仓）
    """
    side = str(side or "").upper()

    # 做多 + 大盘偏空 → 逆势
    if side == "LONG" and direction.btc_direction == "BEARISH":
        return direction.countertrend_omega_mult

    # 做空 + 大盘偏多 → 逆势
    if side == "SHORT" and direction.btc_direction == "BULLISH":
        return direction.countertrend_omega_mult

    # 做多 + 大盘偏多 → 顺势
    if side == "LONG" and direction.btc_direction == "BULLISH":
        return direction.trend_follow_omega_mult

    # 做空 + 大盘偏空 → 顺势
    if side == "SHORT" and direction.btc_direction == "BEARISH":
        return direction.trend_follow_omega_mult

    # 方向不明确
    return 1.0


def compute_lagging_priority(
    symbol_change_pct: float,
    avg_change_pct: float,
    direction: str,
) -> float:
    """计算滞涨/滞跌优先级分数（顺势方向）。

    强多时：涨幅低于均值的币 → 做多优先（滞涨补涨）
    强空时：跌幅低于均值的币 → 做空优先（滞跌补跌）

    返回 0-1 分数，越高越优先。
    """
    direction = str(direction or "").upper()

    if direction == "BULLISH":
        # 强多：找涨幅低于均值的币做多
        # avg_change_pct = 市场平均涨幅, symbol_change_pct = 该币涨幅
        # 涨得少 → 差距大 → 优先级高
        if symbol_change_pct < avg_change_pct:
            return min(1.0, (avg_change_pct - symbol_change_pct) / 5.0)
        return 0.0

    elif direction == "BEARISH":
        # 强空：找跌幅低于均值的币做空
        # 跌得少 → 还有下跌空间 → 优先级高
        if symbol_change_pct > avg_change_pct:
            return min(1.0, (symbol_change_pct - avg_change_pct) / 5.0)
        return 0.0

    return 0.0
