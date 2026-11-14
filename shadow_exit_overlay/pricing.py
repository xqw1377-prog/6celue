"""价格盈亏、跳空止损与情景滑点。主路径不加编造滑点。"""

from __future__ import annotations

import math

from shadow_exit_overlay.schema import Event


def side_sign(side: str) -> int:
    if side == "LONG":
        return 1
    if side == "SHORT":
        return -1
    raise ValueError(side)


def price_pnl(side: str, entry: float, exit_px: float, qty: float) -> float:
    return (float(exit_px) - float(entry)) * abs(float(qty)) * side_sign(side)


def apply_adverse_slippage(side: str, price: float, bps: float) -> float:
    if bps == 0:
        return float(price)
    # 多头卖出向下滑，空头买回向上滑。
    return float(price) * (1.0 - side_sign(side) * float(bps) / 10_000.0)


def stop_touched(side: str, bar: Event, stop: float, eps: float) -> bool:
    assert bar.low is not None and bar.high is not None
    if side == "LONG":
        return bar.low <= stop * (1.0 + eps)
    return bar.high >= stop * (1.0 - eps)


def stop_is_beyond_open(side: str, open_px: float, stop: float) -> bool:
    if side == "LONG":
        return open_px <= stop
    return open_px >= stop


def conservative_stop_price(side: str, bar: Event, stop: float) -> tuple[float, str]:
    """跳空穿过止损时用开盘价，否则用止损价。不用更有利的收盘或影线。"""
    assert bar.open is not None
    if stop_is_beyond_open(side, bar.open, stop):
        return float(bar.open), "gap_open"
    return float(stop), "stop_price"


def level_inside(bar: Event, level: float, eps: float) -> bool:
    assert bar.low is not None and bar.high is not None
    return (bar.low * (1.0 - eps)) <= level <= (bar.high * (1.0 + eps))


def intra_bar_order(side: str, bar: Event, stop: float | None, favorable: float | None, eps: float) -> str:
    """止损与有利目标都落在同一根振幅内、且开盘不能排序时，返回 unorderable。"""
    if stop is None or favorable is None or bar.open is None:
        return "none"
    if not level_inside(bar, stop, eps) or not level_inside(bar, favorable, eps):
        return "none"
    if side == "LONG":
        if favorable <= stop:
            return "none"
        if bar.open <= stop:
            return "ordered_gap_stop"
        if bar.open >= favorable:
            return "ordered_gap_favorable"
        return "unorderable"
    if favorable >= stop:
        return "none"
    if bar.open >= stop:
        return "ordered_gap_stop"
    if bar.open <= favorable:
        return "ordered_gap_favorable"
    return "unorderable"


def execution_window(decision_close_ts: int, bar: Event, bar_duration_ms: int, tolerance: float) -> str:
    """信号成交只能用决策收盘之后的另一根 K 的开盘。"""
    assert bar.open_ts_ms is not None and bar.close_ts_ms is not None
    if bar.close_ts_ms <= decision_close_ts:
        return "same_bar"
    if bar.open_ts_ms < decision_close_ts:
        return "open_before_decision"
    slack = max(1, int(bar_duration_ms * tolerance))
    if bar.open_ts_ms > decision_close_ts + slack:
        return "exec_window_missed"
    return "ok"


def finite(value: float | None) -> bool:
    return value is not None and isinstance(value, (int, float)) and math.isfinite(float(value))
