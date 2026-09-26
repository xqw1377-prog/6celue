"""
Alpha_Override Global State Module

BTC direction tracking for the Alpha Override elastic filter system.
Provides global singleton access to BTC's current market direction.

Direction States:
- LONG: BTC is in uptrend (omega > threshold, price near 4H high)
- SHORT: BTC is in downtrend (omega > threshold, price near 4H low)  
- FLAT: No clear direction (omega below threshold or in neutral zone)
- UNKNOWN: Not yet initialized
"""

from __future__ import annotations

import logging
import threading
from collections import deque
from dataclasses import dataclass
from statistics import mean
from pathlib import Path
from typing import Optional
import os

logger = logging.getLogger("alpha_override")


class MasterDirection:
    """BTC Master Direction 类型化常量，替代裸字符串比较。"""
    LONG = "MASTER_LONG"
    SHORT = "MASTER_SHORT"
    NEUTRAL = "MASTER_NEUTRAL"

# Use same STATE_DIR as dashboard/state.py for cross-process communication
_v5_state_dir = os.environ.get("V5_STATE_DIR")
if _v5_state_dir:
    STATE_DIR = Path(_v5_state_dir)
else:
    _local_appdata = os.environ.get("LOCALAPPDATA")
    if _local_appdata:
        _base = Path(_local_appdata)
    else:
        _base = Path.home() / "AppData" / "Local"
    STATE_DIR = _base / "6celue" / "dashboard_state"
BTC_STATE_PATH = STATE_DIR / "btc_direction.json"

# Omega neutral zone thresholds (for BTC trend detection)
BTC_OMEGA_NEUTRAL_LOW = 1.4
BTC_OMEGA_NEUTRAL_HIGH = 2.8

# EMA Trend Bias thresholds
BTC_EMA_200_PERIOD = 200  # 200周期EMA作为主趋势线
BTC_EMA_50_PERIOD = 50   # 50周期EMA作为短期趋势线

# Trend Bias: 趋势偏见参数
BULLISH_THRESHOLD = 0.005  # Price > EMA200 + 0.5% = 牛市
BEARISH_THRESHOLD = -0.005  # Price < EMA200 - 0.5% = 熊市
# 中间区域 = 震荡市 (可双向开单)

# Alpha Override parameters - 逆向税收机制 (Conflict Penalty)
# 严重冲突: edge x2.0, risk x0.3
SEVERE_CONFLICT_EDGE_MULT = 2.0
SEVERE_CONFLICT_RISK_MULT = 0.3

# 豁免条件
OMEGA_STRONG_THRESHOLD = 2.0  # Omega超过历史均值2倍以上豁免
RELATIVE_STRENGTH_THRESHOLD = 1.5  # 相对强弱>1.5豁免


@dataclass
class BTCDirectionState:
    direction: str = "UNKNOWN"
    omega: float = 0.0
    vol_ratio: float = 0.0
    turnover_3m: float = 0.0
    price: float = 0.0
    h_max_4h: float = 0.0
    l_min_4h: float = 0.0
    ema_200: float = 0.0  # 200周期EMA
    ema_50: float = 0.0   # 50周期EMA
    ema50_4h: float = 0.0
    ema200_4h: float = 0.0
    ret_72h: float = 0.0
    htf_structure: str = ""
    htf_ready: bool = False
    conflict_count: int = 0
    override_count: int = 0
    timestamp: float = 0.0
    # V5 Live Stable: BTC master ready 判定
    valid_bar_count: int = 0  # 连续有效 close 的3m bar 数


class BTCDirectionManager:
    """Thread-safe global BTC direction manager"""
    
    _instance: Optional[BTCDirectionState] = None
    _lock = threading.Lock()
    _btc_position: str = "NONE"  # BTC actual position: LONG, SHORT, NONE
    _price_hist: deque[float] = deque(maxlen=512)
    _turnover_hist: deque[float] = deque(maxlen=512)
    
    @classmethod
    def get_instance(cls) -> BTCDirectionState:
        """Get or create the global BTC direction state singleton"""
        with cls._lock:
            if cls._instance is None:
                cls._instance = BTCDirectionState()
            return cls._instance
    
    @classmethod
    def update_position(cls, position_side: str) -> None:
        """Update BTC's actual position direction"""
        with cls._lock:
            ps = str(position_side or "NONE").upper()
            if ps in {"BUY", "LONG"}:
                cls._btc_position = "LONG"
            elif ps in {"SELL", "SHORT"}:
                cls._btc_position = "SHORT"
            else:
                cls._btc_position = "NONE"
    
    @classmethod
    def get_position(cls) -> str:
        """Get BTC's actual position direction (from exchange)"""
        return cls._btc_position
    
    @classmethod
    def get_master_direction(cls) -> str:
        """
        Get BTC Master Trend based on price momentum, NOT position.
        
        趋势判断逻辑:
        - EMA50 > EMA200: 多头趋势 (MasterDirection.LONG)
        - EMA50 < EMA200: 空头趋势 (MasterDirection.SHORT)
        - 数据不足: 中性 (MasterDirection.NEUTRAL)
        """
        state = cls.get_instance()
        bias_thr = float(os.environ.get("BTC_MASTER_BIAS_THR", "0.01") or 0.01)
        
        # EMA50 和 EMA200 都有效时才判断
        if state.ema_50 > 0 and state.ema_200 > 0:
            price_bias = 0.0
            if state.price > 0 and state.ema_200 > 0:
                price_bias = (state.price - state.ema_200) / state.ema_200

            if state.ema_50 > state.ema_200:
                if state.price > 0 and state.price < state.ema_50:
                    return MasterDirection.NEUTRAL
                if bias_thr > 0 and price_bias < bias_thr:
                    return MasterDirection.NEUTRAL
                return MasterDirection.LONG  # 多头趋势
            elif state.ema_50 < state.ema_200:
                if state.price > 0 and state.price > state.ema_50:
                    return MasterDirection.NEUTRAL
                if bias_thr > 0 and price_bias > -bias_thr:
                    return MasterDirection.NEUTRAL
                return MasterDirection.SHORT  # 空头趋势
            else:
                return MasterDirection.NEUTRAL  # 中性
        
        # 数据不足时回退到趋势偏见判断
        trend = cls.get_trend_bias()
        if trend == "BULLISH":
            return MasterDirection.LONG
        elif trend == "BEARISH":
            return MasterDirection.SHORT
        else:
            return MasterDirection.NEUTRAL
    
    N_READY_BARS: int = 200

    @classmethod
    def _ready_bars_required(cls) -> int:
        try:
            v = int(float(os.environ.get("BTC_MASTER_READY_BARS", str(int(cls.N_READY_BARS))) or cls.N_READY_BARS))
        except Exception:
            v = int(cls.N_READY_BARS)
        if v < 20:
            v = 20
        return int(v)

    @classmethod
    def is_master_ready(cls) -> bool:
        """方向唯一裁判 BTC master 是否已就绪 (可测试条件).

        条件 (需全部满足):
          - EMA50 > 0 且 EMA200 > 0 (非默认值)
          - 最近连续 N_READY_BARS 根 3m bar 的 close 有效
        """
        state = cls.get_instance()
        if state.ema_50 <= 0 or state.ema_200 <= 0:
            return False
        if state.price <= 0:
            return False
        if state.valid_bar_count < cls._ready_bars_required():
            return False
        return True

    @classmethod
    def get_ready_diagnostics(cls) -> dict:
        state = cls.get_instance()
        return {
            "ready": cls.is_master_ready(),
            "ema_50": state.ema_50,
            "ema_200": state.ema_200,
            "price": state.price,
            "valid_bar_count": state.valid_bar_count,
            "required_bars": cls._ready_bars_required(),
        }

    @classmethod
    def update(
        cls,
        omega: float,
        vol_ratio: float,
        price: float,
        turnover_3m: float = 0.0,
        h_max_4h: float = 0.0,
        l_min_4h: float = 0.0,
        ema_200: float = 0.0,
        ema_50: float = 0.0,
        timestamp: float = 0.0
    ) -> str:
        """
        Update BTC direction based on current market state.
        Returns the new direction state.
        """
        state = cls.get_instance()
        
        state.omega = omega
        state.vol_ratio = vol_ratio
        state.turnover_3m = float(turnover_3m or 0.0)
        state.price = price
        state.h_max_4h = h_max_4h
        state.l_min_4h = l_min_4h
        state.ema_200 = ema_200
        state.ema_50 = ema_50
        state.timestamp = timestamp
        if price > 0:
            cls._price_hist.append(float(price))
        if state.turnover_3m > 0:
            cls._turnover_hist.append(float(state.turnover_3m))

        # V5 Live Stable: 连续有效 3m close 计数 (ready 判定)
        if price > 0 and ema_50 > 0 and ema_200 > 0:
            state.valid_bar_count = min(state.valid_bar_count + 1, 10_000)
        else:
            state.valid_bar_count = 0

        # Determine direction based on Omega and position
        if omega < BTC_OMEGA_NEUTRAL_LOW:
            # Omega too low - no clear direction (neutral zone)
            new_direction = "FLAT"
        elif omega > BTC_OMEGA_NEUTRAL_HIGH:
            # High omega - check if near 4H high or low
            if h_max_4h > 0 and l_min_4h > 0:
                # Calculate distance to edges
                dist_to_high = (h_max_4h - price) / price if price > 0 else 1.0
                dist_to_low = (price - l_min_4h) / price if price > 0 else 1.0
                
                if dist_to_high < dist_to_low:
                    new_direction = "LONG"   # Near 4H high, expect up
                else:
                    new_direction = "SHORT"  # Near 4H low, expect down
            else:
                new_direction = "FLAT"  # No valid 4H data
        else:
            # Medium omega - still in neutral zone
            new_direction = "FLAT"
        
        old_direction = state.direction
        state.direction = new_direction
        
        return new_direction

    @classmethod
    def get_burst_state(cls) -> dict:
        bars = int(float(os.environ.get("BTC_BURST_BARS", "5") or 5))
        thr_pct = float(os.environ.get("BTC_BURST_RET_PCT", "0.8") or 0.8)
        bars = max(2, min(60, bars))
        if len(cls._price_hist) < bars + 1:
            return {"burst": "NONE", "ret_pct": 0.0, "bars": bars, "thr_pct": thr_pct}
        p0 = float(cls._price_hist[-(bars + 1)] or 0.0)
        p1 = float(cls._price_hist[-1] or 0.0)
        if p0 <= 0 or p1 <= 0:
            return {"burst": "NONE", "ret_pct": 0.0, "bars": bars, "thr_pct": thr_pct}
        ret_pct = (p1 / p0 - 1.0) * 100.0
        state = cls.get_instance()
        burst = "NONE"
        if thr_pct > 0 and ret_pct >= thr_pct and state.price > 0 and state.ema_50 > 0 and state.price >= state.ema_50:
            burst = "LONG"
        elif thr_pct > 0 and ret_pct <= -thr_pct and state.price > 0 and state.ema_50 > 0 and state.price <= state.ema_50:
            burst = "SHORT"
        return {"burst": burst, "ret_pct": round(ret_pct, 3), "bars": bars, "thr_pct": thr_pct}

    @classmethod
    def get_momentum_pct(cls, bars: int = 0) -> Optional[float]:
        """近 bars 根 3m bar 的 BTC 动量(收益率)，历史不足返回 None。

        bars 默认读 V5_BTC_MOMENTUM_BARS (240 = 12h)。
        用于极端动量闸门：EMA200 bias 太慢，感知不到 12h 级别的急涨急跌。
        """
        if bars <= 0:
            try:
                bars = int(float(os.environ.get("V5_BTC_MOMENTUM_BARS", "240") or 240))
            except Exception:
                bars = 240
        bars = max(10, min(500, bars))
        with cls._lock:
            if len(cls._price_hist) < bars + 1:
                return None
            p0 = float(cls._price_hist[-(bars + 1)] or 0.0)
            p1 = float(cls._price_hist[-1] or 0.0)
        if p0 <= 0 or p1 <= 0:
            return None
        return p1 / p0 - 1.0

    @classmethod
    def get_turnover_exhaustion_state(cls) -> dict:
        lookback = int(float(os.environ.get("BTC_TURNOVER_LOOKBACK_BARS", "20") or 20))
        peak_window = int(float(os.environ.get("BTC_TURNOVER_PEAK_WINDOW", "6") or 6))
        spike_ratio_thr = float(os.environ.get("BTC_TURNOVER_SPIKE_RATIO_THR", "1.8") or 1.8)
        decay_ratio_max = float(os.environ.get("BTC_TURNOVER_DECAY_RATIO_MAX", "0.72") or 0.72)
        min_live_ratio = float(os.environ.get("BTC_TURNOVER_MIN_LIVE_RATIO", "1.05") or 1.05)
        lookback = max(5, min(120, lookback))
        peak_window = max(3, min(20, peak_window))
        if len(cls._turnover_hist) < lookback + 2 or len(cls._price_hist) < 3:
            return {
                "active": False,
                "side": "NONE",
                "turnover_ratio": 0.0,
                "peak_ratio": 0.0,
                "decay_ratio": 0.0,
                "ret_pct": 0.0,
            }
        hist = list(cls._turnover_hist)
        base_window = hist[-(lookback + 1):-1]
        base_mean = float(mean(base_window)) if base_window else 0.0
        if base_mean <= 0:
            return {
                "active": False,
                "side": "NONE",
                "turnover_ratio": 0.0,
                "peak_ratio": 0.0,
                "decay_ratio": 0.0,
                "ret_pct": 0.0,
            }
        cur_turnover = float(hist[-1] or 0.0)
        recent_peak = float(max(hist[-(peak_window + 1):-1] or [0.0]) or 0.0)
        turnover_ratio = cur_turnover / base_mean if base_mean > 0 else 0.0
        peak_ratio = recent_peak / base_mean if base_mean > 0 else 0.0
        decay_ratio = cur_turnover / recent_peak if recent_peak > 0 else 1.0
        bars = int(float(os.environ.get("BTC_BURST_BARS", "5") or 5))
        bars = max(2, min(60, bars))
        prices = list(cls._price_hist)
        p0 = float(prices[-(bars + 1)] or 0.0) if len(prices) >= bars + 1 else 0.0
        p1 = float(prices[-1] or 0.0)
        ret_pct = ((p1 / p0 - 1.0) * 100.0) if p0 > 0 and p1 > 0 else 0.0
        side = "LONG" if ret_pct >= 0 else "SHORT"
        active = (
            peak_ratio >= spike_ratio_thr
            and turnover_ratio >= min_live_ratio
            and decay_ratio <= decay_ratio_max
            and abs(ret_pct) >= float(os.environ.get("BTC_BURST_RET_PCT", "0.8") or 0.8)
        )
        return {
            "active": bool(active),
            "side": side if active else "NONE",
            "turnover_ratio": round(turnover_ratio, 3),
            "peak_ratio": round(peak_ratio, 3),
            "decay_ratio": round(decay_ratio, 3),
            "ret_pct": round(ret_pct, 3),
        }
    
    @classmethod
    def get_direction(cls) -> str:
        """Get current BTC direction"""
        return cls.get_instance().direction
    
    @classmethod
    def get_trend_bias(cls) -> str:
        """
        获取BTC趋势偏见：牛市/熊市/震荡
        
        Returns:
            "BULLISH": 价格在EMA200上方，大趋势向上
            "BEARISH": 价格在EMA200下方，大趋势向下
            "FLAT": 价格在EMA200附近，震荡市
        """
        state = cls.get_instance()
        
        if state.ema_200 <= 0 or state.price <= 0:
            return "FLAT"
        dist_ratio = (state.price - state.ema_200) / state.ema_200

        if dist_ratio > BULLISH_THRESHOLD:
            return "BULLISH"
        elif dist_ratio < BEARISH_THRESHOLD:
            return "BEARISH"
        else:
            return "FLAT"

    @classmethod
    def update_htf(
        cls,
        *,
        ema50_4h: float = 0.0,
        ema200_4h: float = 0.0,
        ret_72h: float = 0.0,
        structure: str = "",
        ready: bool = False,
    ) -> None:
        state = cls.get_instance()
        state.ema50_4h = float(ema50_4h or 0.0)
        state.ema200_4h = float(ema200_4h or 0.0)
        state.ret_72h = float(ret_72h or 0.0)
        state.htf_structure = str(structure or "")
        state.htf_ready = bool(ready)

    @classmethod
    def get_htf_bias(cls) -> str:
        state = cls.get_instance()
        if not state.htf_ready and state.ema200_4h <= 0:
            return "FLAT"
        struct = str(state.htf_structure or "").upper()
        if struct == "HHHL" and state.ret_72h > 0:
            return "BULLISH"
        if struct == "LHLL" and state.ret_72h < 0:
            return "BEARISH"
        px = float(state.price or 0.0)
        e200 = float(state.ema200_4h or 0.0)
        if px > 0 and e200 > 0:
            dist = (px - e200) / e200
            if dist > BULLISH_THRESHOLD and state.ret_72h > 0:
                return "BULLISH"
            if dist < BEARISH_THRESHOLD and state.ret_72h < 0:
                return "BEARISH"
        return "FLAT"
    
    @classmethod
    def is_short_allowed(cls) -> bool:
        """
        检查是否允许做空
        
        Returns:
            True: 允许做空
            False: 禁止做空（牛市或震荡市Omega<1.0）
        """
        master = cls.get_master_direction()
        state = cls.get_instance()
        if master == MasterDirection.LONG:
            return False
        if master == MasterDirection.SHORT:
            return True
        return state.omega >= BTC_OMEGA_NEUTRAL_HIGH
    
    @classmethod
    def is_long_allowed(cls) -> bool:
        """
        检查是否允许做多
        
        Returns:
            True: 允许做多
            False: 禁止做多（熊市或震荡市Omega<1.0）
        """
        master = cls.get_master_direction()
        state = cls.get_instance()
        if master == MasterDirection.SHORT:
            return False
        if master == MasterDirection.LONG:
            return True
        return state.omega >= BTC_OMEGA_NEUTRAL_HIGH
    
    @classmethod
    def is_neutral(cls) -> bool:
        """Check if BTC is in neutral zone (should not trigger filters)"""
        return cls.get_instance().direction == "FLAT"
    
    @classmethod
    def increment_conflict(cls) -> None:
        """Increment conflict counter"""
        state = cls.get_instance()
        state.conflict_count += 1
    
    @classmethod
    def increment_override(cls) -> None:
        """Increment override trigger counter"""
        state = cls.get_instance()
        state.override_count += 1
    
    @classmethod
    def get_stats(cls) -> dict:
        """Get current statistics"""
        state = cls.get_instance()
        return {
            "direction": state.direction,
            "omega": state.omega,
            "vol_ratio": state.vol_ratio,
            "turnover_3m": state.turnover_3m,
            "price": state.price,
            "conflict_count": state.conflict_count,
            "override_count": state.override_count,
            "timestamp": state.timestamp
        }
    
    @classmethod
    def reset(cls) -> None:
        """Reset state (for testing)"""
        with cls._lock:
            cls._instance = BTCDirectionState()
            cls._btc_position = "NONE"
            cls._price_hist.clear()
            cls._turnover_hist.clear()


def check_alpha_override(
    target_symbol: str,
    target_direction: str,
    edge_threshold: float,
    risk_pct: float,
    target_omega: float = 0.0,
    target_omega_mean: float = 0.0
) -> dict:
    """
    Alpha Override filter check - 逆向税收机制 + 趋势偏见过滤器
    
    趋势偏见 (Trend Bias):
    - BULLISH (EMA200 + 0.5%): 仅允许做多，禁止做空
    - BEARISH (EMA200 - 0.5%): 仅允许做空，禁止做多
    - FLAT (震荡): 恢复均值回归，Omega >= 1.0才允许开单
    
    逆向税收机制:
    - 门槛惩罚: edge x 2.0
    - 仓位惩罚: risk x 0.3 (仅30%仓位)
    - 豁免条件: Omega超过历史均值2倍以上，仅执行仓位减半
    """
    # Don't apply to BTC itself
    sym = str(target_symbol or "").upper()
    base = sym.replace("USDT", "")
    if sym == "BTCUSDT" or base == "BTC":
        return {
            "allowed": True,
            "adjusted_edge": edge_threshold,
            "adjusted_risk": risk_pct,
            "reason": "BTC itself - no override",
            "triggered": False
        }
    
    # ========== 趋势偏见过滤器 (Trend Bias Filter) ==========
    # 获取BTC趋势偏见：牛市/熊市/震荡
    trend_bias = BTCDirectionManager.get_trend_bias()
    btc_omega = BTCDirectionManager.get_instance().omega
    
    logger.info(f"[AlphaOverride] {target_symbol} {target_direction} | BTC Trend: {trend_bias} (EMA200={BTCDirectionManager.get_instance().ema_200:.2f}, omega={btc_omega:.3f})")
    
    # ========== 方向偏见 (仅日志, 不再硬拦) ==========
    # V5 Live Stable 铁律1: 方向唯一裁判 = BTC master (在 main_v5.py BTC_MASTER_GATE 做)
    # Alpha Override 不得返回 allowed=False, 此处只记录提示, 不阻断
    if target_direction == "SHORT" and not BTCDirectionManager.is_short_allowed():
        logger.info(
            f"[AlphaOverride:ADVISORY] {target_symbol} SHORT vs {trend_bias} trend "
            f"(EMA200={BTCDirectionManager.get_instance().ema_200:.2f}) | BTC omega={btc_omega:.3f} "
            f"(direction decision delegated to BTC_MASTER_GATE)"
        )
    if target_direction == "LONG" and not BTCDirectionManager.is_long_allowed():
        logger.info(
            f"[AlphaOverride:ADVISORY] {target_symbol} LONG vs {trend_bias} trend "
            f"(EMA200={BTCDirectionManager.get_instance().ema_200:.2f}) | BTC omega={btc_omega:.3f} "
            f"(direction decision delegated to BTC_MASTER_GATE)"
        )

    # ========== 以下是原有的逆向税收机制 ==========
    # Get BTC Master Trend based on actual position
    btc_master = BTCDirectionManager.get_master_direction()  # MasterDirection.LONG/SHORT/NEUTRAL
    
    # If BTC is neutral (no position), don't apply penalty
    if btc_master == MasterDirection.NEUTRAL:
        return {
            "allowed": True,
            "adjusted_edge": edge_threshold,
            "adjusted_risk": risk_pct,
            "reason": "BTC in neutral position - no penalty",
            "triggered": False
        }
    
    # Map BTC Master Trend to signal direction (基于EMA趋势，不是持仓)
    btc_trend = "LONG" if btc_master == MasterDirection.LONG else "SHORT"
    
    # No target direction
    if target_direction == "FLAT":
        return {
            "allowed": True,
            "adjusted_edge": edge_threshold,
            "adjusted_risk": risk_pct,
            "reason": "No target direction",
            "triggered": False
        }
    
    # Check for trend conflict (信号与BTC趋势相反)
    trend_conflict = (btc_trend != target_direction)
    
    if trend_conflict:
        # Increment counters
        BTCDirectionManager.increment_conflict()
        
        # Check for exemption: 超强独立行情
        exempt = False
        exempt_reason = ""
        
        if target_omega > 0 and target_omega_mean > 0:
            omega_ratio = target_omega / target_omega_mean
            if omega_ratio >= OMEGA_STRONG_THRESHOLD:
                exempt = True
                exempt_reason = f"Omega ratio {omega_ratio:.1f}x >= {OMEGA_STRONG_THRESHOLD}x threshold"
        
        # Apply 轻缩仓 (V5 Live Stable: 铁律3 禁止动态改 edge; 仅保留 risk 轻缩仓)
        if not exempt:
            BTCDirectionManager.increment_override()

            # edge 保持不变 (铁律3: 风险/override 层不得改信号阈值)
            adjusted_edge = edge_threshold
            # 仓位轻惩罚: risk x 0.5 (advisory)
            adjusted_risk = risk_pct * 0.5
            reason = f"CONFLICT(advisory): {target_symbol} {target_direction} opposes BTC {btc_master}. Risk x0.5 (edge unchanged)"

            logger.info(f"[CONFLICT] {target_symbol} {target_direction} opposes BTC {btc_master}. Action: Risk x0.5 (advisory, edge unchanged)")

            return {
                "allowed": True,
                "adjusted_edge": adjusted_edge,
                "adjusted_risk": adjusted_risk,
                "reason": reason,
                "triggered": True,
                "original_edge": edge_threshold,
                "original_risk": risk_pct,
                "conflict_type": "ADVISORY"
            }
        else:
            # 豁免: 仅执行仓位减半
            adjusted_edge = edge_threshold
            adjusted_risk = risk_pct * 0.5
            reason = f"EXEMPT: 超强独立行情 - {exempt_reason}"
            
            logger.info(f"[CONFLICT] {target_symbol} EXEMPTED - {exempt_reason}. Risk x0.5")
            
            return {
                "allowed": True,
                "adjusted_edge": adjusted_edge,
                "adjusted_risk": adjusted_risk,
                "reason": reason,
                "triggered": True,
                "original_edge": edge_threshold,
                "original_risk": risk_pct,
                "conflict_type": "EXEMPTED"
            }
    
    # No conflict - normal parameters
    return {
        "allowed": True,
        "adjusted_edge": edge_threshold,
        "adjusted_risk": risk_pct,
        "reason": "Direction aligned with BTC",
        "triggered": False
    }
