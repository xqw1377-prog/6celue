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
from dataclasses import dataclass
from pathlib import Path
from typing import Optional
import os

logger = logging.getLogger("alpha_override")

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
    price: float = 0.0
    h_max_4h: float = 0.0
    l_min_4h: float = 0.0
    ema_200: float = 0.0  # 200周期EMA
    ema_50: float = 0.0   # 50周期EMA
    conflict_count: int = 0
    override_count: int = 0
    timestamp: float = 0.0


class BTCDirectionManager:
    """Thread-safe global BTC direction manager"""
    
    _instance: Optional[BTCDirectionState] = None
    _lock = threading.Lock()
    _btc_position: str = "NONE"  # BTC actual position: LONG, SHORT, NONE
    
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
        - EMA50 > EMA200: 多头趋势 (MASTER_LONG)
        - EMA50 < EMA200: 空头趋势 (MASTER_SHORT)
        - 数据不足: 中性 (MASTER_NEUTRAL)
        """
        state = cls.get_instance()
        
        # EMA50 和 EMA200 都有效时才判断
        if state.ema_50 > 0 and state.ema_200 > 0:
            if state.ema_50 > state.ema_200:
                return "MASTER_LONG"  # 多头趋势
            elif state.ema_50 < state.ema_200:
                return "MASTER_SHORT"  # 空头趋势
            else:
                return "MASTER_NEUTRAL"  # 中性
        
        # 数据不足时回退到趋势偏见判断
        trend = cls.get_trend_bias()
        if trend == "BULLISH":
            return "MASTER_LONG"
        elif trend == "BEARISH":
            return "MASTER_SHORT"
        else:
            return "MASTER_NEUTRAL"
    
    @classmethod
    def update(
        cls,
        omega: float,
        price: float,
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
        state.price = price
        state.h_max_4h = h_max_4h
        state.l_min_4h = l_min_4h
        state.ema_200 = ema_200
        state.ema_50 = ema_50
        state.timestamp = timestamp
        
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
            return "FLAT"  # 数据不足时默认震荡
        
        # 计算价格与EMA200的距离比例
        dist_ratio = (state.price - state.ema_200) / state.ema_200
        
        if dist_ratio > BULLISH_THRESHOLD:
            return "BULLISH"
        elif dist_ratio < BEARISH_THRESHOLD:
            return "BEARISH"
        else:
            return "FLAT"
    
    @classmethod
    def is_short_allowed(cls) -> bool:
        """
        检查是否允许做空
        
        Returns:
            True: 允许做空
            False: 禁止做空（牛市或震荡市Omega<1.0）
        """
        trend = cls.get_trend_bias()
        state = cls.get_instance()
        
        # 熊市：允许做空
        if trend == "BEARISH":
            return True
        
        # 牛市：禁止做空
        if trend == "BULLISH":
            return False
        
        # 震荡市：仅当Omega >= 1.0时允许做空
        if state.omega >= 1.0:
            return True
        
        return False
    
    @classmethod
    def is_long_allowed(cls) -> bool:
        """
        检查是否允许做多
        
        Returns:
            True: 允许做多
            False: 禁止做多（熊市或震荡市Omega<1.0）
        """
        trend = cls.get_trend_bias()
        state = cls.get_instance()
        
        # 牛市：允许做多
        if trend == "BULLISH":
            return True
        
        # 熊市：禁止做多
        if trend == "BEARISH":
            return False
        
        # 震荡市：仅当Omega >= 1.0时允许做多
        if state.omega >= 1.0:
            return True
        
        return False
    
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
    if target_symbol == "BTCUSDT":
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
    
    # 强制方向锁定
    if target_direction == "SHORT":
        if not BTCDirectionManager.is_short_allowed():
            reason = f"SHORT_BLOCKED: {trend_bias} trend (EMA200={BTCDirectionManager.get_instance().ema_200:.2f})"
            logger.warning(f"[AlphaOverride] {reason} | BTC omega={btc_omega:.3f}")
            return {
                "allowed": False,
                "adjusted_edge": edge_threshold,
                "adjusted_risk": 0,
                "reason": reason,
                "triggered": True,
                "blocked": True
            }
    
    if target_direction == "LONG":
        if not BTCDirectionManager.is_long_allowed():
            reason = f"LONG_BLOCKED: {trend_bias} trend (EMA200={BTCDirectionManager.get_instance().ema_200:.2f})"
            logger.warning(f"[AlphaOverride] {reason} | BTC omega={btc_omega:.3f}")
            return {
                "allowed": False,
                "adjusted_edge": edge_threshold,
                "adjusted_risk": 0,
                "reason": reason,
                "triggered": True,
                "blocked": True
            }
    
    # ========== 以下是原有的逆向税收机制 ==========
    # Get BTC Master Trend based on actual position
    btc_master = BTCDirectionManager.get_master_direction()  # MASTER_LONG, MASTER_SHORT, MASTER_NEUTRAL
    
    # If BTC is neutral (no position), don't apply penalty
    if btc_master == "MASTER_NEUTRAL":
        return {
            "allowed": True,
            "adjusted_edge": edge_threshold,
            "adjusted_risk": risk_pct,
            "reason": "BTC in neutral position - no penalty",
            "triggered": False
        }
    
    # Map BTC Master Trend to signal direction (基于EMA趋势，不是持仓)
    btc_trend = "LONG" if btc_master == "MASTER_LONG" else "SHORT"
    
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
        
        # Apply 逆向税收机制 (Conflict Penalty)
        if not exempt:
            BTCDirectionManager.increment_override()
            
            # 门槛惩罚: edge x 2.0
            adjusted_edge = edge_threshold * SEVERE_CONFLICT_EDGE_MULT
            # 仓位惩罚: risk x 0.3 (仅30%仓位)
            adjusted_risk = risk_pct * SEVERE_CONFLICT_RISK_MULT
            reason = f"CONFLICT: {target_symbol} signal {target_direction} opposes BTC {btc_master}. Edge x2.0, Risk x0.3"
            
            logger.info(f"[CONFLICT] {target_symbol} signal {target_direction} opposes BTC {btc_master}. Action: Threshold x2.0, Risk x0.3")
            
            return {
                "allowed": True,
                "adjusted_edge": adjusted_edge,
                "adjusted_risk": adjusted_risk,
                "reason": reason,
                "triggered": True,
                "original_edge": edge_threshold,
                "original_risk": risk_pct,
                "conflict_type": "SEVERE"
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
