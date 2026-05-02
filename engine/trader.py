"""
V4 实时交易引擎 — 完美复刻回测逻辑

交易端核心模块: 逐根 K 线处理, 输出可执行交易指令。

┌──────────────────────────────────────────────────────────┐
│ 数据流:                                                    │
│   3M OHLCV bar → V4LiveTrader.on_bar() → TradeSignal/管理  │
│                                                            │
│ 信号层 (与回测 gen_signals 完全一致):                         │
│   1. 排除 RVR 事件 (entity > 3x 均值)                       │
│   2. Ω ∈ (omega_low, omega_high)                           │
│   3. 缩量: vol_ratio < vol_max                             │
│   4. 4H 边缘触发: close 在 h_max_4h/l_min_4h 边内           │
│   5. (可选) κ 方向过滤                                      │
│                                                            │
│ 出场层 (与回测 bt_v4 完全一致):                               │
│   1. ATR 止损: entry ± ATR × atr_sl                        │
│   2. Trailing stop: 浮盈 ≥ trail_step 时拉升止损             │
│   3. Max R:R cap: 强制止盈                                  │
│   4. Max hold bars: 超时平仓                                │
│   5. 成本内嵌: fee+slip 各 0.06%/side                       │
└──────────────────────────────────────────────────────────┘

用法:
    from engine.trader import V4LiveTrader
    trader = V4LiveTrader.from_config("config/strategies/btc02_golden.json")
    for bar in stream:
        events = trader.on_bar(bar)
        for evt in events:
            print(evt)  # OPEN_LONG / OPEN_SHORT / CLOSE_xxx
"""

from __future__ import annotations

import json
import math
import logging
from logging.handlers import RotatingFileHandler
import time
import os
from collections import deque
from dataclasses import dataclass, field, asdict
from enum import Enum
from pathlib import Path
from typing import Optional

# Alpha Override imports
from engine.alpha_override import check_alpha_override, BTCDirectionManager
# V5 Live Stable: Direction Fuse (保险丝层)
from engine.direction_fuse import DirectionFuse

_diag_disable = str(os.environ.get("V5_DIAGNOSTICS_LOG_DISABLE", "") or "").strip().lower() in {"1", "true", "yes", "y", "on"}
_diag_path_raw = str(os.environ.get("V5_DIAGNOSTICS_LOG_PATH", "") or "").strip()
DIAGNOSTICS_LOG_PATH = Path(_diag_path_raw) if _diag_path_raw else Path("./shared/vault/stargold/diagnostics.log")

logger = logging.getLogger("diagnostics")
logger.setLevel(logging.INFO)
logger.propagate = False
if _diag_disable:
    logger.disabled = True
if (not _diag_disable) and (not any(isinstance(h, RotatingFileHandler) for h in logger.handlers)):
    try:
        DIAGNOSTICS_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
        handler = RotatingFileHandler(
            DIAGNOSTICS_LOG_PATH,
            maxBytes=256 * 1024 * 1024,
            backupCount=3,
            encoding="utf-8",
            delay=False,
        )
        handler.setLevel(logging.INFO)
        formatter = logging.Formatter("%(asctime)s - %(message)s")
        handler.setFormatter(formatter)
        logger.addHandler(handler)
    except Exception:
        pass

MAX_PRICE_RISK = 0.015
ABSOLUTE_MAX_MARGIN_LOSS = 0.7


# ═══════════════════════════════════════════════════
# 数据模型
# ═══════════════════════════════════════════════════

class Side(str, Enum):
    LONG = "LONG"
    SHORT = "SHORT"


class EventType(str, Enum):
    OPEN_LONG = "OPEN_LONG"
    OPEN_SHORT = "OPEN_SHORT"
    CLOSE_STOP = "CLOSE_STOP"         # 止损平仓
    CLOSE_TRAIL = "CLOSE_TRAIL"       # 追踪止损平仓
    CLOSE_MAX_RR = "CLOSE_MAX_RR"     # 最大 R:R 止盈
    CLOSE_TIMEOUT = "CLOSE_TIMEOUT"   # 超时平仓
    REDUCE_PRINCIPAL_OUT = "REDUCE_PRINCIPAL_OUT"
    CLOSE_DRAWDOWN_TP = "CLOSE_DRAWDOWN_TP"
    REDUCE_BTC_REVERSAL = "REDUCE_BTC_REVERSAL"
    CLOSE_BTC_REVERSAL = "CLOSE_BTC_REVERSAL"
    CLOSE_LOGIC_KILL = "CLOSE_LOGIC_KILL"     # 逻辑失效止损 (均值回归前提破产)
    CLOSE_TIME_DECAY = "CLOSE_TIME_DECAY"     # 时间成本止损 (平庸单清理)
    TRAIL_UPDATE = "TRAIL_UPDATE"     # 追踪止损更新


@dataclass
class Bar:
    """单根 3M K 线"""
    timestamp: str        # ISO 8601 或 unix ms
    open: float
    high: float
    low: float
    close: float
    volume: float


@dataclass
class TrendBar:
    timestamp_ms: int
    open: float
    high: float
    low: float
    close: float
    volume: float


@dataclass
class TradeEvent:
    """交易事件 — 前端可直接执行的指令"""
    event: EventType
    coin: str
    timestamp: str        # 触发时间 (K 线 timestamp)
    bar_index: int        # 当前 K 线序号

    # 开仓字段
    side: Optional[Side] = None
    signal_tier: str = ""
    entry_price: float = 0.0       # 建议入场价 (含滑点)
    entry_price_raw: float = 0.0   # 原始入场价 (不含成本)
    stop_loss: float = 0.0         # 初始止损价
    risk_distance: float = 0.0     # 止损距离 (ATR × atr_sl)
    atr_value: float = 0.0         # 当前 ATR 值
    position_risk_pct: float = 0.0 # 仓位风险比例 (5%)
    target_leverage: int = 0
    target_notional_usd: float = 0.0
    target_quantity: float = 0.0
    sizing_mode: str = ""
    instruction_source: str = ""

    # 平仓字段
    close_price: float = 0.0       # 平仓价
    pnl_r: float = 0.0            # R-multiple 收益
    hold_bars: int = 0            # 持仓 K 线数
    close_ratio: float = 1.0

    # 追踪止损更新
    new_trail_stop: float = 0.0    # 新追踪止损价
    best_r: float = 0.0           # 最大有利偏移 (R)

    # 信号层诊断
    omega: float = 0.0
    vol_ratio: float = 0.0
    kappa_mom5: float = 0.0

    # Zero-Liquidation 预挂止损价格 (70%保证金亏损线)
    zero_liquidation_sl: float = 0.0
    audit_id: str = ""
    audit_score: float = 0.0
    audit_decision: str = ""
    audit_step_pct: float = 0.0
    audit_reason: str = ""

    def to_dict(self) -> dict:
        d = asdict(self)
        d["event"] = self.event.value
        if self.side:
            d["side"] = self.side.value
        return d


@dataclass
class OpenPosition:
    """活跃持仓状态"""
    side: Side
    entry_bar: int             # 入场 K 线序号
    entry_price: float         # 含成本入场价
    entry_price_raw: float     # 原始入场价
    stop_loss: float           # 当前止损价 (会被 trailing 修改)
    risk_distance: float       # ATR × atr_sl
    initial_stop_loss: float = 0.0
    best_r: float = 0.0        # 最大有利偏移
    best_gain_pct: float = 0.0
    position_qty: float = 0.0
    cost_per_side: float = 0.0
    entry_time: float = 0.0     # 开仓时间戳
    confirmed: bool = False     # 是否已在交易所实际成交（防止“下单失败但本地认为已持仓”）
    stop_stage: int = 0         # 8502 阶段止损状态机（0/1/2/3）
    last_stop_update_bar: int = -1
    stage3_anchor_high: float = 0.0
    stage3_anchor_low: float = 0.0
    
    # 背离检测状态 (GHOST_GUARD 防御模式)
    divergence_detected: bool = False       # 是否检测到背离
    divergence_bars_count: int = 0          # 背离持续 K 线数
    tight_trail_mode: bool = False          # 是否启用紧凑追踪 (0.1R)
    tight_trail_step: float = 0.1           # 紧凑追踪步长 (0.1R)
    guard_activation_bar: int = -1          # 激活防御模式的 K 线序号
    btc_reversal_reduced: bool = False
    _max_rr_harvested: bool = False
    principal_out_done: bool = False
    drawdown_tp_done: bool = False
    dream_mode_active: bool = False
    dream_mode_trigger_r: float = 0.0
    dream_harvest_ratio: float = 0.0
    hermes_audit_last_step_pct: float = 0.0
    hermes_audit_last_ts: float = 0.0
    hermes_audit_last_bar: int = -1
    hermes_audit_pending_id: str = ""
    hermes_stop_state: str = "A_INITIAL"
    hermes_last_decision: str = ""
    hermes_last_score: float = 0.0
    hermes_last_reason: str = ""
    hermes_last_tighten_pct: float = 0.0
    hermes_last_apply_failed_bar: int = -999999
    hermes_deep_worst_price: float = 0.0


# ═══════════════════════════════════════════════════
# 滚动指标缓冲区
# ═══════════════════════════════════════════════════

class RollingBuffer:
    """固定窗口滚动缓冲区, 支持 sum/max/min 增量计算"""

    def __init__(self, window: int) -> None:
        self.window = window
        self._buf: deque[float] = deque(maxlen=window)
        self._sum: float = 0.0
        self._count: int = 0
        self._push_count: int = 0  # 累计 push 次数, 用于定期修正浮点漂移

    def push(self, val: float) -> None:
        if self._count >= self.window:
            old = self._buf[0]
            self._sum -= old
        else:
            self._count += 1
        self._buf.append(val)
        self._sum += val
        self._push_count += 1
        # 每 10000 次 push 重算 sum, 防止浮点漂移
        if self._push_count % 10000 == 0:
            self._sum = sum(self._buf)

    @property
    def ready(self) -> bool:
        return self._count >= self.window

    @property
    def mean(self) -> float:
        return self._sum / self._count if self._count > 0 else 0.0

    @property
    def total(self) -> float:
        return self._sum

    def max_val(self) -> float:
        return max(self._buf) if self._buf else 0.0

    def min_val(self) -> float:
        return min(self._buf) if self._buf else 0.0


# ═══════════════════════════════════════════════════
# V4 实时交易引擎
# ═══════════════════════════════════════════════════

class V4LiveTrader:
    """
    逐根 K 线处理, 完美复刻 V4 回测逻辑。

    每次调用 on_bar(bar) 返回 0~N 个 TradeEvent:
      - OPEN_LONG / OPEN_SHORT: 开仓信号 (含入场价、止损价、风险比例)
      - CLOSE_xxx: 平仓信号 (含平仓价、R-multiple 收益)
      - TRAIL_UPDATE: 追踪止损拉升 (含新止损价)
    """

    def __init__(
        self,
        coin: str,
        # 信号层
        omega_low: float,
        omega_high: float,
        edge_thr: float,
        use_kappa_filter: bool,
        vol_max: float,
        # 出场层
        atr_sl: float,
        atr_period: int,
        trail_step: float,
        max_rr: float,
        cooldown: int,
        confirm_bars: int,
        max_hold_bars: int,
        risk_pct: float,
        # 成本
        cost_per_side: float,
        omega_low_mult: float = 1.0,
        omega_high_mult: float = 1.0,
        principal_out_r: float = 0.0,
        principal_out_ratio: float = 0.0,
        principal_out_gain_pct: float = 0.0,
        drawdown_tp_pct: float = 0.0,
        drawdown_tp_min_hwm_r: float = 0.0,
        drawdown_tp_hwm_gain_pct: float = 0.0,
        drawdown_tp_min_best_gain_pct: float = 0.0,
        profit_protect_mode: str = "",
        gear_iso_gain_pct: float = 20.0,
        gear_start_lock_gain_pct: float = 30.0,
        gear_step_gain_pct: float = 10.0,
        gear_step_lock_pct: float = 10.0,
        gear_timeout_hold_bars: int = 300,
        gear_timeout_step_gain_pct: float = 5.0,
        gear_deadzone_shrink_per_hour_pct: float = 1.0,
        # κ/Ω 窗口
        kappa_window: int = 480,
    ) -> None:
        self.coin = coin

        # 信号层参数
        self.omega_low = omega_low
        self.omega_high = omega_high
        self.omega_low_mult = float(omega_low_mult or 1.0)
        self.omega_high_mult = float(omega_high_mult or 1.0)
        self.edge_thr = edge_thr
        self.use_kappa_filter = use_kappa_filter
        self.vol_max = vol_max

        # 出场层参数
        self.atr_sl = atr_sl
        self.atr_period = atr_period
        self.trail_step = trail_step
        self.max_rr = max_rr
        self.cooldown = cooldown
        self.confirm_bars = confirm_bars
        self.max_hold_bars = max_hold_bars
        self.risk_pct = risk_pct
        self.cost_per_side = cost_per_side

        self.principal_out_r = float(principal_out_r or 0.0)
        self.principal_out_ratio = float(principal_out_ratio or 0.0)
        self.principal_out_gain_pct = float(principal_out_gain_pct or 0.0)
        self.drawdown_tp_pct = float(drawdown_tp_pct or 0.0)
        self.drawdown_tp_min_hwm_r = float(drawdown_tp_min_hwm_r or 0.0)
        self.drawdown_tp_hwm_gain_pct = float(drawdown_tp_hwm_gain_pct or 0.0)
        self.drawdown_tp_min_best_gain_pct = float(drawdown_tp_min_best_gain_pct or 0.0)

        self.profit_protect_mode = str(profit_protect_mode or "").strip().lower()
        self.gear_iso_gain_pct = float(gear_iso_gain_pct or 0.0)
        self.gear_start_lock_gain_pct = float(gear_start_lock_gain_pct or 0.0)
        self.gear_step_gain_pct = float(gear_step_gain_pct or 0.0)
        self.gear_step_lock_pct = float(gear_step_lock_pct or 0.0)
        self.gear_timeout_hold_bars = int(gear_timeout_hold_bars or 0)
        self.gear_timeout_step_gain_pct = float(gear_timeout_step_gain_pct or 0.0)
        self.gear_deadzone_shrink_per_hour_pct = float(gear_deadzone_shrink_per_hour_pct or 0.0)
        
        # Zero-Liquidation 防爆仓参数
        self.max_price_risk = MAX_PRICE_RISK
        self.max_margin_loss_ratio = ABSOLUTE_MAX_MARGIN_LOSS
        self.absolute_max_margin_loss = ABSOLUTE_MAX_MARGIN_LOSS
        self.actual_leverage: int = 0
        self.live_leverage: int = 0       # 实际交易所杠杆 (由 main_v5 在开仓时设置)
        self._last_liquidation_check_ts: float = 0.0
        
        # [8502-Elite] Lock-in Ladder 参数
        self.stage1_roi = 0.5   # Stage 1: ROI ≥ 50% → 移到开仓价
        self.stage2_roi = 1.0  # Stage 2: ROI ≥ 100% → 锁定 50% 利润
        self.stage3_roi = 2.0  # Stage 3: ROI ≥ 200% → 启动动态追踪
        
        # ATR 自适应参数
        self._atr_24h_mean: float = 0.0  # 24h ATR 均值
        self._atr_history: deque[float] = deque(maxlen=24 * 20)  # 20天 ATR 历史
        self.volatility_high_threshold = 1.3   # 高波动阈值
        self.volatility_low_threshold = 0.7    # 低波动阈值
        
        # [Dynamic-Gearbox] 动态变速箱参数
        self._btc_direction_cache: str = "NONE"
        self.signal_tier: str = "B"  # S/A/B 等级
        
        # GHOST_GUARD 防御模式参数 (背离检测 + 阶梯化离场)
        self.divergence_confirm_bars: int = 3          # 背离确认 K 线数
        self.relative_strength_threshold: float = 1.5  # 相对强弱阈值 (≥1.5 豁免)
        self.tight_trail_multiplier: float = 0.2       # 紧凑追踪乘数 (原始步长 × 0.2)
        self._omega_history: deque[float] = deque(maxlen=20)  # Omega 历史 (计算相对强度)
        
        # Alpha Override state tracking
        self._alpha_override_adjusted: dict | None = None

        # κ/Ω 物理层
        self.kappa_window = kappa_window
        self._turnover_ma_window: int = int(float(os.environ.get("VOLUME_SURGE_WINDOW", "20") or 20))
        self._turnover_surge_factor: float = float(os.environ.get("VOLUME_SURGE_FACTOR", "2.5") or 2.5)
        self._turnover_surge_consec_req: int = int(float(os.environ.get("VOLUME_SURGE_CONSEC", "1") or 1))
        self._volume_surge_firewall: bool = bool(int(os.environ.get("VOLUME_SURGE_FIREWALL", "1") or 1))
        self._vpe_enabled: bool = bool(int(os.environ.get("VPE_DECISION_ENABLE", "1") or 1))
        self._vpe_allow_follow: bool = bool(int(os.environ.get("VPE_ALLOW_FOLLOW", "0") or 0))
        self._vpe_v_rev_min: float = float(os.environ.get("VPE_V_REV_MIN", "1.2") or 1.2)
        self._vpe_k_rev_max: float = float(os.environ.get("VPE_K_REV_MAX", "0.8") or 0.8)
        self._vpe_e_rev_max: float = float(os.environ.get("VPE_E_REV_MAX", "0.8") or 0.8)
        self._vpe_k_trend_min: float = float(os.environ.get("VPE_K_TREND_MIN", "1.4") or 1.4)
        self._vpe_e_trend_min: float = float(os.environ.get("VPE_E_TREND_MIN", "1.4") or 1.4)
        self._vpe_v_vac_max: float = float(os.environ.get("VPE_V_VAC_MAX", "0.7") or 0.7)
        self._vpe_k_vac_min: float = float(os.environ.get("VPE_K_VAC_MIN", "1.5") or 1.5)
        self._vpe_e_vac_min: float = float(os.environ.get("VPE_E_VAC_MIN", "1.5") or 1.5)
        self._vpe_follow_requires_btc: bool = bool(int(os.environ.get("VPE_FOLLOW_REQUIRES_BTC", "1") or 1))

        # 滚动缓冲区
        self._amp_buf = RollingBuffer(kappa_window)     # Σ|close-open|
        self._vol_buf = RollingBuffer(kappa_window)     # Σvolume
        self._entity_buf = RollingBuffer(kappa_window)  # 24H 实体均值
        self._vol_mean_buf = RollingBuffer(kappa_window) # 24H 成交量均值
        self._turnover_mean_buf = RollingBuffer(self._turnover_ma_window)
        self._turnover_24h_buf = RollingBuffer(kappa_window)
        self._disp_24h_buf = RollingBuffer(kappa_window)
        self._eff_24h_buf = RollingBuffer(kappa_window)
        self._h_4h_buf = RollingBuffer(80)   # 4H high (shift(1))
        self._l_4h_buf = RollingBuffer(80)   # 4H low (shift(1))
        self._kappa_hist: deque[float] = deque(maxlen=5) # κ 短期历史 (5根)

        # ATR
        self._tr_buf = RollingBuffer(atr_period)
        self._prev_close: Optional[float] = None
        self._prev_high: Optional[float] = None
        self._prev_low: Optional[float] = None
        self._adx_period: int = 14
        self._adx_ready_count: int = 0
        self._adx_smoothed_tr: float = 0.0
        self._adx_smoothed_plus_dm: float = 0.0
        self._adx_smoothed_minus_dm: float = 0.0
        self._adx_value: float = float("nan")
        self._cur_adx: float = float("nan")
        self._cur_pdi: float = float("nan")
        self._cur_mdi: float = float("nan")

        # 状态
        self._bar_idx: int = -1
        self._position: Optional[OpenPosition] = None
        self._last_exit_bar: int = -999999
        self._pending_signal_bar: int = -1
        self._pending_signal_side: Optional[Side] = None
        self._force_flatten_pending: bool = False  # 防双向开单标志
        self._last_flatten_ts: float = 0.0  # 上次平仓时间戳
        self._desync_fix_count: dict = {}  # 防重复强平计数
        self._last_open_attempt_bar: int = -1
        self._last_open_block_reason: str = ""

        # 当前根指标 (用于诊断输出)
        self._cur_omega: float = 0.0
        self._cur_vol_ratio: float = 0.0
        self._cur_kappa_mom5: float = 0.0
        self._cur_h_max_4h: float = 0.0
        self._cur_l_min_4h: float = 0.0
        self._cur_is_event: bool = False
        self._cur_atr: float = float("nan")
        self._cur_price: float = 0.0  # 当前价格，用于状态显示
        self._cur_volume: float = 0.0
        self._cur_turnover_3m: float = 0.0
        self._cur_turnover_ratio_20: float = float("nan")
        self._turnover_surge_consec: int = 0
        self._cur_disp_abs: float = 0.0
        self._cur_efficiency: float = float("nan")

        self._shadow_dc_enable: bool = bool(int(os.environ.get("V5_SHADOW_DC_ENABLE", "1") or 1))
        self._shadow_dc_last_bar: int = -1
        self._shadow_dc_ctx: dict | None = None
        self._shadow_dc_diag: dict = {
            "bars": 0,
            "range": 0,
            "trend": 0,
            "exhaust": 0,
            "high": 0,
            "low": 0,
            "open": 0,
            "sleep": 0,
            "wait": 0,
            "recheck": 0,
            "veto": 0,
        }
        self._cur_v_ratio: float = float("nan")
        self._cur_k_ratio: float = float("nan")
        self._cur_e_ratio: float = float("nan")
        self._last_vpe_decision: str = ""
        
        # EMA 趋势指标 (用于Alpha Override趋势偏见)
        self._ema_200: float = 0.0  # 200周期EMA
        self._ema_50: float = 0.0   # 50周期EMA
        self._prev_ema_200: float = 0.0
        self._ema_period_200: int = 200
        self._ema_period_50: int = 50
        self._ema_init_complete: bool = False  # EMA初始化完成标志
        self._ema_price_buf: list = []  # EMA初始化用价格缓冲区
        self._ema200_slope_pct: float = 0.0
        self._trend_slope_threshold_pct: float = 0.0002
        self._trend_bars_1h: deque[TrendBar] = deque(maxlen=24 * 30)
        self._trend_live_bucket_ms: int = -1
        self._trend_live_bar_1h: Optional[TrendBar] = None

        # 诊断限频 (避免刷屏)
        self._last_omega_nan_log_ts: float = 0.0

    def _effective_leverage(self, leverage: Optional[float] = None) -> float:
        if leverage is not None and float(leverage or 0.0) > 0:
            return float(leverage)
        if float(getattr(self, "actual_leverage", 0) or 0.0) > 0:
            return float(self.actual_leverage)
        if float(getattr(self, "live_leverage", 0) or 0.0) > 0:
            return float(self.live_leverage)
        return 0.0

    def get_current_max_loss_pct(self, leverage: Optional[float] = None) -> float:
        effective_leverage = self._effective_leverage(leverage)
        if effective_leverage <= 0:
            return float(self.absolute_max_margin_loss)
        if effective_leverage <= 40.0:
            v = max(0.0, effective_leverage * 0.01)
            return min(float(self.absolute_max_margin_loss), v)
        v = max(0.0, effective_leverage * 0.012)
        return min(float(self.absolute_max_margin_loss), v)

    def get_margin_loss_distance(self, entry_price: float, leverage: Optional[float] = None) -> float:
        effective_leverage = self._effective_leverage(leverage)
        if entry_price <= 0:
            return 0.0
        if effective_leverage > 0:
            return float(entry_price) * self.get_current_max_loss_pct(effective_leverage) / effective_leverage
        return float(entry_price) * float(self.absolute_max_margin_loss)

    def get_dynamic_stop_limit(self, entry_price: float, side: Side, leverage: Optional[float] = None) -> float:
        distance = self.get_margin_loss_distance(entry_price, leverage)
        if side == Side.LONG:
            return float(entry_price) - distance
        return float(entry_price) + distance

    def calibrate_stop_loss(self, entry_price: float, side: Side, stop_loss: float, leverage: Optional[float] = None) -> tuple[float, float, float, bool]:
        effective_leverage = self._effective_leverage(leverage)
        max_loss_pct = self.get_current_max_loss_pct(effective_leverage if effective_leverage > 0 else None)
        dynamic_stop_limit = self.get_dynamic_stop_limit(entry_price, side, effective_leverage if effective_leverage > 0 else None)
        adjusted = False
        calibrated_stop = float(stop_loss)
        if side == Side.LONG:
            if calibrated_stop < dynamic_stop_limit:
                calibrated_stop = dynamic_stop_limit
                adjusted = True
        elif calibrated_stop > dynamic_stop_limit:
            calibrated_stop = dynamic_stop_limit
            adjusted = True
        return calibrated_stop, dynamic_stop_limit, max_loss_pct, adjusted

    def set_actual_leverage(self, leverage: float) -> None:
        effective = int(float(leverage or 0.0)) if float(leverage or 0.0) > 0 else 0
        self.actual_leverage = effective
        self.live_leverage = effective

    @classmethod
    def from_config(cls, config_path: str, coin: str = "") -> "V4LiveTrader":
        """从 JSON 配置文件创建 Trader 实例"""
        with open(config_path, "r", encoding="utf-8") as f:
            cfg = json.load(f)

        sig = cfg["signal"]
        ex = cfg["exit_rules"]
        cost = cfg["cost_model"]

        if not coin:
            # 从 strategy_id 推断币种
            sid = cfg.get("strategy_id", "")
            coin = sid.split("02")[0].upper() if "02" in sid else sid.upper()

        coin_key = str(coin or "").upper()
        omega_low_mult = float(os.environ.get(f"V5_OMEGA_LOW_MULT_{coin_key}", os.environ.get("V5_OMEGA_LOW_MULT", "")) or 0.0)
        omega_high_mult = float(os.environ.get(f"V5_OMEGA_HIGH_MULT_{coin_key}", os.environ.get("V5_OMEGA_HIGH_MULT", "")) or 0.0)
        omega_mult = os.environ.get(f"V5_OMEGA_MULT_{coin_key}", os.environ.get("V5_OMEGA_MULT"))
        if omega_mult is None:
            omega_mult = os.environ.get(f"VPE_POST_OMEGA_MULT_{coin_key}", os.environ.get("VPE_POST_OMEGA_MULT"))
        if omega_mult is not None and str(omega_mult).strip() != "":
            v = float(omega_mult)
            omega_low_mult = v
            omega_high_mult = v
        if omega_low_mult <= 0:
            omega_low_mult = float(os.environ.get(f"VPE_POST_OMEGA_LOW_MULT_{coin_key}", os.environ.get("VPE_POST_OMEGA_LOW_MULT", "1.0")) or 1.0)
        if omega_high_mult <= 0:
            omega_high_mult = float(os.environ.get(f"VPE_POST_OMEGA_HIGH_MULT_{coin_key}", os.environ.get("VPE_POST_OMEGA_HIGH_MULT", "1.0")) or 1.0)

        pp = ex.get("profit_protect") or {}
        if not isinstance(pp, dict):
            pp = {}
        pp_mode = str(pp.get("mode", "") or "").strip().lower()

        return cls(
            coin=coin,
            omega_low=sig["omega_range"][0],
            omega_high=sig["omega_range"][1],
            omega_low_mult=omega_low_mult,
            omega_high_mult=omega_high_mult,
            edge_thr=sig["edge_threshold"],
            use_kappa_filter=sig["kappa_direction_filter"],
            vol_max=sig["volume_ratio_max"],
            atr_sl=ex["atr_sl_multiplier"],
            atr_period=ex["atr_period"],
            trail_step=ex["trailing_step"],
            max_rr=ex["max_rr"],
            cooldown=ex["cooldown_bars"],
            confirm_bars=ex["confirm_bars"],
            max_hold_bars=ex["max_hold_bars"],
            risk_pct=ex["risk_pct"],
            cost_per_side=cost["total_per_side"],
            principal_out_r=float(ex.get("principal_out_r", 0.0) or 0.0),
            principal_out_ratio=float(ex.get("principal_out_ratio", 0.0) or 0.0),
            principal_out_gain_pct=float(ex.get("principal_out_gain_pct", 0.0) or 0.0),
            drawdown_tp_pct=float(ex.get("drawdown_tp_pct", 0.0) or 0.0),
            drawdown_tp_min_hwm_r=float(ex.get("drawdown_tp_min_hwm_r", 0.0) or 0.0),
            drawdown_tp_hwm_gain_pct=float(ex.get("drawdown_tp_hwm_gain_pct", 0.0) or 0.0),
            drawdown_tp_min_best_gain_pct=float(ex.get("drawdown_tp_min_best_gain_pct", 0.0) or 0.0),
            profit_protect_mode=pp_mode,
            gear_iso_gain_pct=float(pp.get("iso_gain_pct", 20.0) or 20.0),
            gear_start_lock_gain_pct=float(pp.get("start_lock_gain_pct", 30.0) or 30.0),
            gear_step_gain_pct=float(pp.get("step_gain_pct", 10.0) or 10.0),
            gear_step_lock_pct=float(pp.get("step_lock_pct", 10.0) or 10.0),
            gear_timeout_hold_bars=int(pp.get("timeout_hold_bars", 300) or 300),
            gear_timeout_step_gain_pct=float(pp.get("timeout_step_gain_pct", 5.0) or 5.0),
            gear_deadzone_shrink_per_hour_pct=float(pp.get("deadzone_shrink_per_hour_pct", 1.0) or 1.0),
        )

    # ─────────────────────────────────────────
    # 核心: 逐根 K 线处理
    # ─────────────────────────────────────────

    def on_bar(self, bar: Bar) -> list[TradeEvent]:
        """
        处理一根新的 3M K 线, 返回交易事件列表。

        前端每 3 分钟调用一次, 按返回的事件执行交易。
        
        交易流程 (6步):
        1. 信号生成: 基于Ω/κ物理指标生成交易信号
        2. 信号过滤: 应用RVR事件、缩量、4H边缘等过滤条件
        3. 开仓: 计算仓位大小、设置止损、执行交易
        4. 持仓监控: 实时监控价格变动和止损状态
        5. 止盈: 达到最大 R:R 或追踪止损触发时止盈
        6. 止损: 触及 ATR 止损或超时平仓
        """
        self._bar_idx += 1
        self._cur_price = bar.close  # 更新当前价格
        self._cur_volume = bar.volume
        self._update_trend_history(bar)
        events: list[TradeEvent] = []

        # 0. 更新 EMA 趋势指标
        self._update_ema(bar.close)

        # 1. 更新指标 (信号生成的基础)
        self._update_indicators(bar)
        self._update_shadow_decision_chain(bar)
        if str(self.coin or "").upper() == "BTC":
            try:
                BTCDirectionManager.update_position("NONE")
                BTCDirectionManager.update(
                    omega=float(self._cur_omega) if not math.isnan(self._cur_omega) else 0.0,
                    vol_ratio=float(self._cur_vol_ratio) if not math.isnan(self._cur_vol_ratio) else 0.0,
                    price=float(self._cur_price or 0.0),
                    turnover_3m=float(getattr(self, "_cur_turnover_3m", 0.0) or 0.0),
                    h_max_4h=float(getattr(self, "_cur_h_max_4h", 0.0) or 0.0),
                    l_min_4h=float(getattr(self, "_cur_l_min_4h", 0.0) or 0.0),
                    ema_200=float(getattr(self, "_ema_200", 0.0) or 0.0),
                    ema_50=float(getattr(self, "_ema_50", 0.0) or 0.0),
                    timestamp=time.time(),
                )
            except Exception:
                pass

        # 2. 检查持仓管理 (监控→止盈止亏)
        if self._position is not None:
            pos_events = self._manage_position(bar)
            events.extend(pos_events)

        # 3. 检查 confirm_bars 延迟入场 (信号过滤的一部分)
        if (self._pending_signal_bar >= 0
                and self._bar_idx == self._pending_signal_bar + self.confirm_bars):
            open_evt = self._try_open(bar)
            if open_evt:
                events.append(open_evt)
                # 入场根立即检查止损/追踪 (与回测 bt_v4 一致: 从 eb 开始循环)
                if self._position is not None:
                    pos_events = self._manage_position(bar)
                    events.extend(pos_events)
            self._pending_signal_bar = -1
            self._pending_signal_side = None

        # 4. 生成新信号 (信号生成)
        if self._position is None and self._pending_signal_bar < 0:
            signal = self._check_signal(bar)
            if signal is not None:
                if self.confirm_bars == 0:
                    # 立即入场 (开仓)
                    open_evt = self._try_open(bar, signal)
                    if open_evt:
                        events.append(open_evt)
                        # 入场根立即检查止损/追踪 (与回测 bt_v4 一致)
                        if self._position is not None:
                            pos_events = self._manage_position(bar)
                            events.extend(pos_events)
                else:
                    # 延迟确认 (信号过滤)
                    self._pending_signal_bar = self._bar_idx
                    self._pending_signal_side = signal

        return events

    def _update_shadow_decision_chain(self, bar: Bar) -> None:
        if not self._shadow_dc_enable:
            return
        if self._shadow_dc_last_bar == self._bar_idx:
            return

        self._shadow_dc_last_bar = self._bar_idx

        if not (self._turnover_24h_buf.ready and self._disp_24h_buf.ready and self._eff_24h_buf.ready):
            self._shadow_dc_ctx = {"ready": False, "reason": "NotReady", "bar_index": int(self._bar_idx)}
            return

        v_ratio = float(self._cur_v_ratio)
        k_ratio = float(self._cur_k_ratio)
        e_ratio = float(self._cur_e_ratio)
        if math.isnan(v_ratio) or math.isnan(k_ratio) or math.isnan(e_ratio):
            self._shadow_dc_ctx = {"ready": False, "reason": "NaN", "bar_index": int(self._bar_idx)}
            return

        try:
            from engine.decision_chain import VPEThresholds, run_decision_chain

            thresholds = VPEThresholds(
                v_rev_min=float(self._vpe_v_rev_min),
                k_rev_max=float(self._vpe_k_rev_max),
                e_rev_max=float(self._vpe_e_rev_max),
                k_trend_min=float(self._vpe_k_trend_min),
                e_trend_min=float(self._vpe_e_trend_min),
                v_vac_max=float(self._vpe_v_vac_max),
                k_vac_min=float(self._vpe_k_vac_min),
                e_vac_min=float(self._vpe_e_vac_min),
            )

            turn_ratio_20 = float(self._cur_turnover_ratio_20) if not math.isnan(self._cur_turnover_ratio_20) else 0.0
            omega = float(self._cur_omega) if not math.isnan(self._cur_omega) else 0.0
            omega_low_eff = float(self.omega_low) * float(self.omega_low_mult)
            omega_high_eff = float(self.omega_high) * float(self.omega_high_mult)

            btc_bias = ""
            try:
                btc_bias = str(BTCDirectionManager.get_trend_bias() or "")
            except Exception:
                btc_bias = ""

            cooldown_active = bool(self._bar_idx <= self._last_exit_bar + self.cooldown)
            duplicate_check = bool(self._position is not None or self._pending_signal_bar >= 0)

            ctx = run_decision_chain(
                coin=str(self.coin),
                bar_idx=int(self._bar_idx),
                close=float(bar.close),
                h_max_4h=float(self._cur_h_max_4h),
                l_min_4h=float(self._cur_l_min_4h),
                edge_thr=float(self.edge_thr),
                v_ratio=v_ratio,
                k_ratio=k_ratio,
                e_ratio=e_ratio,
                turn_ratio_20=turn_ratio_20,
                turnover_surge_consec=int(self._turnover_surge_consec),
                last_exit_bar=int(self._last_exit_bar),
                cooldown_bars=int(self.cooldown),
                is_up_bar=bool(bar.close >= bar.open and (self._prev_close is None or bar.close >= self._prev_close)),
                is_down_bar=bool(bar.close <= bar.open and (self._prev_close is None or bar.close <= self._prev_close)),
                btc_direction=btc_bias,
                omega=omega,
                omega_low=float(omega_low_eff),
                omega_high=float(omega_high_eff),
                thresholds=thresholds,
                duplicate_check=duplicate_check,
                cooldown_active=cooldown_active,
            )

            self._shadow_dc_diag["bars"] = int(self._shadow_dc_diag.get("bars", 0)) + 1
            if ctx.regime.value == "RANGE":
                self._shadow_dc_diag["range"] = int(self._shadow_dc_diag.get("range", 0)) + 1
            elif ctx.regime.value == "TREND":
                self._shadow_dc_diag["trend"] = int(self._shadow_dc_diag.get("trend", 0)) + 1
            elif ctx.regime.value == "EXHAUSTION":
                self._shadow_dc_diag["exhaust"] = int(self._shadow_dc_diag.get("exhaust", 0)) + 1

            if ctx.edge_touch.value == "HIGH":
                self._shadow_dc_diag["high"] = int(self._shadow_dc_diag.get("high", 0)) + 1
            elif ctx.edge_touch.value == "LOW":
                self._shadow_dc_diag["low"] = int(self._shadow_dc_diag.get("low", 0)) + 1

            if ctx.final_action == "OPEN_REVERSE":
                self._shadow_dc_diag["open"] = int(self._shadow_dc_diag.get("open", 0)) + 1
            elif ctx.final_action == "SLEEP_REVERSE":
                self._shadow_dc_diag["sleep"] = int(self._shadow_dc_diag.get("sleep", 0)) + 1
            elif ctx.final_action == "WAIT_CONFIRM":
                self._shadow_dc_diag["wait"] = int(self._shadow_dc_diag.get("wait", 0)) + 1
            elif ctx.final_action == "RECHECK_REVERSE":
                self._shadow_dc_diag["recheck"] = int(self._shadow_dc_diag.get("recheck", 0)) + 1

            if ctx.veto.value != "ALLOW":
                self._shadow_dc_diag["veto"] = int(self._shadow_dc_diag.get("veto", 0)) + 1

            self._shadow_dc_ctx = {
                "ready": True,
                "bar_index": int(self._bar_idx),
                "regime": ctx.regime.value,
                "edge_touch": ctx.edge_touch.value,
                "edge_distance": float(ctx.edge_distance),
                "vpe_decision": ctx.vpe_decision.value,
                "vpe_reason": str(ctx.vpe_reason or ""),
                "exhaustion": ctx.exhaustion.value,
                "reverse_eligibility": ctx.reverse_eligibility.value,
                "veto": ctx.veto.value,
                "veto_reason": str(ctx.veto_reason or ""),
                "final_action": ctx.final_action,
                "btc_bias": btc_bias,
                "omega_low_eff": float(omega_low_eff),
                "omega_high_eff": float(omega_high_eff),
            }
        except Exception as e:
            self._shadow_dc_ctx = {"ready": False, "reason": f"Error:{e}", "bar_index": int(self._bar_idx)}

    # ─────────────────────────────────────────
    # EMA 趋势指标更新
    # ─────────────────────────────────────────

    def _update_ema(self, price: float) -> None:
        """
        更新 EMA 趋势指标
        
        EMA = α * Price + (1-α) * EMA_prev
        α = 2 / (period + 1)
        """
        if price <= 0:
            return
        
        # 初始化: 使用简单移动平均作为 EMA 初始值
        if not self._ema_init_complete:
            # 收集足够的数据点后初始化
            self._ema_price_buf.append(price)
            if len(self._ema_price_buf) >= max(self._ema_period_200, self._ema_period_50):
                # 计算初始 SMA 作为 EMA 起点
                sma_200 = sum(self._ema_price_buf[-self._ema_period_200:]) / self._ema_period_200
                sma_50 = sum(self._ema_price_buf[-self._ema_period_50:]) / self._ema_period_50
                self._ema_200 = sma_200
                self._ema_50 = sma_50
                self._prev_ema_200 = sma_200
                self._ema200_slope_pct = 0.0
                self._ema_init_complete = True
                self._ema_price_buf.clear()  # 清空缓冲区节省内存
        else:
            # EMA 递推计算
            alpha_200 = 2 / (self._ema_period_200 + 1)
            alpha_50 = 2 / (self._ema_period_50 + 1)
            prev_ema_200 = self._ema_200
            self._ema_200 = alpha_200 * price + (1 - alpha_200) * self._ema_200
            self._ema_50 = alpha_50 * price + (1 - alpha_50) * self._ema_50
            self._prev_ema_200 = prev_ema_200
            if prev_ema_200 > 0:
                self._ema200_slope_pct = (self._ema_200 - prev_ema_200) / prev_ema_200
            else:
                self._ema200_slope_pct = 0.0

    def get_symbol_bias(self) -> str:
        if (not self._ema_init_complete) or self._ema_50 <= 0 or self._ema_200 <= 0 or self._cur_price <= 0:
            return "FLAT"
        if (
            self._cur_price > self._ema_50 > self._ema_200
            and self._ema200_slope_pct > self._trend_slope_threshold_pct
        ):
            return "STRONG_BULLISH"
        if (
            self._cur_price < self._ema_50 < self._ema_200
            and self._ema200_slope_pct < -self._trend_slope_threshold_pct
        ):
            return "STRONG_BEARISH"
        return "FLAT"

    def seed_trend_bars_1h(self, bars: list[Bar]) -> None:
        self._trend_bars_1h.clear()
        self._trend_live_bucket_ms = -1
        self._trend_live_bar_1h = None
        for bar in bars:
            ts_ms = self._bar_timestamp_ms(bar.timestamp)
            if ts_ms <= 0:
                continue
            self._trend_bars_1h.append(TrendBar(
                timestamp_ms=ts_ms,
                open=float(bar.open),
                high=float(bar.high),
                low=float(bar.low),
                close=float(bar.close),
                volume=float(bar.volume),
            ))

    def get_trend_bars_1h(self) -> list[TrendBar]:
        bars = list(self._trend_bars_1h)
        if self._trend_live_bar_1h is not None:
            bars.append(self._trend_live_bar_1h)
        return bars

    def _bar_timestamp_ms(self, raw_ts: str | int | float | None) -> int:
        try:
            ts_ms = int(float(raw_ts or 0))
        except (TypeError, ValueError):
            return 0
        if ts_ms <= 0:
            return 0
        if ts_ms < 10_000_000_000:
            ts_ms *= 1000
        return ts_ms

    def _update_trend_history(self, bar: Bar) -> None:
        ts_ms = self._bar_timestamp_ms(bar.timestamp)
        if ts_ms <= 0:
            return
        bucket_ms = (ts_ms // 3_600_000) * 3_600_000
        if self._trend_live_bar_1h is None or bucket_ms != self._trend_live_bucket_ms:
            if self._trend_live_bar_1h is not None:
                self._trend_bars_1h.append(self._trend_live_bar_1h)
            self._trend_live_bucket_ms = bucket_ms
            self._trend_live_bar_1h = TrendBar(
                timestamp_ms=bucket_ms,
                open=float(bar.open),
                high=float(bar.high),
                low=float(bar.low),
                close=float(bar.close),
                volume=float(bar.volume),
            )
            return
        self._trend_live_bar_1h.high = max(float(self._trend_live_bar_1h.high), float(bar.high))
        self._trend_live_bar_1h.low = min(float(self._trend_live_bar_1h.low), float(bar.low))
        self._trend_live_bar_1h.close = float(bar.close)
        self._trend_live_bar_1h.volume += float(bar.volume)

    def _update_indicators(self, bar: Bar) -> None:
        """增量更新全部指标"""

        # True Range
        if self._prev_close is not None:
            tr = max(
                bar.high - bar.low,
                abs(bar.high - self._prev_close),
                abs(bar.low - self._prev_close),
            )
        else:
            tr = bar.high - bar.low
        self._tr_buf.push(tr)

        plus_dm = 0.0
        minus_dm = 0.0
        if self._prev_high is not None and self._prev_low is not None:
            high_diff = bar.high - self._prev_high
            low_diff = self._prev_low - bar.low
            if high_diff > low_diff and high_diff > 0:
                plus_dm = high_diff
            if low_diff > high_diff and low_diff > 0:
                minus_dm = low_diff

        if self._adx_ready_count < self._adx_period:
            self._adx_smoothed_tr += tr
            self._adx_smoothed_plus_dm += plus_dm
            self._adx_smoothed_minus_dm += minus_dm
            self._adx_ready_count += 1
            pdi = float("nan")
            mdi = float("nan")
            adx = float("nan")
        else:
            multiplier = 1.0 / self._adx_period
            self._adx_smoothed_tr = self._adx_smoothed_tr * (1 - multiplier) + tr * multiplier
            self._adx_smoothed_plus_dm = self._adx_smoothed_plus_dm * (1 - multiplier) + plus_dm * multiplier
            self._adx_smoothed_minus_dm = self._adx_smoothed_minus_dm * (1 - multiplier) + minus_dm * multiplier
            pdi = float("nan")
            mdi = float("nan")
            adx = float("nan")
            if self._adx_smoothed_tr > 0:
                pdi = (self._adx_smoothed_plus_dm / self._adx_smoothed_tr) * 100.0
                mdi = (self._adx_smoothed_minus_dm / self._adx_smoothed_tr) * 100.0
                di_sum = pdi + mdi
                if di_sum > 0:
                    dx = (abs(pdi - mdi) / di_sum) * 100.0
                    if math.isnan(self._adx_value):
                        self._adx_value = dx
                    else:
                        self._adx_value = self._adx_value * (1 - multiplier) + dx * multiplier
                    adx = self._adx_value

        self._prev_close = bar.close
        self._prev_high = bar.high
        self._prev_low = bar.low

        # κ/Ω 物理层
        amp = abs(bar.close - bar.open)
        self._amp_buf.push(amp)
        self._vol_buf.push(bar.volume)

        kappa = 0.0
        omega = float("nan")
        theoretical = 0.0
        if self._amp_buf.ready and self._vol_buf.total > 0:
            kappa = self._amp_buf.total / self._vol_buf.total
            theoretical = bar.volume * kappa
            if theoretical > 0:
                omega = amp / theoretical

        # [B方案诊断] BTC omega 详细日志
        if self.coin == "BTC":
            logger.info(
                "[BTC_OMEGA_DBG] amp=%.8f bar_vol=%.6f amp_buf_total=%.6f vol_buf_total=%.6f kappa=%.8f theoretical=%.8f omega=%.8f",
                float(amp),
                float(bar.volume),
                float(self._amp_buf.total),
                float(self._vol_buf.total),
                float(kappa),
                float(theoretical),
                float(omega) if not math.isnan(omega) else 0.0,
            )

        if math.isnan(omega):
            now = time.time()
            if now - self._last_omega_nan_log_ts >= 60.0:
                self._last_omega_nan_log_ts = now
                logger.info(
                    "[%s_V5: OMEGA_NAN | amp_ready=%s vol_total=%.6f bar_vol=%.6f kappa=%.8f theoretical=%.8f amp=%.8f]",
                    self.coin,
                    self._amp_buf.ready,
                    float(self._vol_buf.total),
                    float(bar.volume),
                    float(kappa),
                    float(theoretical),
                    float(amp),
                )

        # κ 动量探针 (5 根短均)
        self._kappa_hist.append(kappa)
        kappa_mom5 = 0.0
        if len(self._kappa_hist) >= 5:
            avg5 = sum(self._kappa_hist) / len(self._kappa_hist)
            kappa_mom5 = kappa - avg5

        # 实体均值 (RVR 事件检测)
        self._entity_buf.push(amp)

        # 成交量均值
        self._vol_mean_buf.push(bar.volume)

        turnover = float(bar.volume) * float(bar.close)
        self._cur_turnover_3m = turnover
        prev_turnover_mean = self._turnover_mean_buf.mean if self._turnover_mean_buf.ready else 0.0
        if prev_turnover_mean > 0:
            self._cur_turnover_ratio_20 = turnover / prev_turnover_mean
        else:
            self._cur_turnover_ratio_20 = float("nan")
        self._turnover_mean_buf.push(turnover)
        if (
            self._turnover_surge_factor > 0
            and not math.isnan(self._cur_turnover_ratio_20)
            and self._cur_turnover_ratio_20 >= self._turnover_surge_factor
        ):
            self._turnover_surge_consec = min(self._turnover_surge_consec + 1, 1000)
        else:
            self._turnover_surge_consec = 0

        disp_abs = abs(float(bar.close) - float(bar.open))
        self._cur_disp_abs = disp_abs
        eff = disp_abs / turnover if turnover > 0 else float("nan")
        self._cur_efficiency = eff

        prev_turnover_24h_mean = self._turnover_24h_buf.mean if self._turnover_24h_buf.ready else 0.0
        prev_disp_24h_mean = self._disp_24h_buf.mean if self._disp_24h_buf.ready else 0.0
        prev_eff_24h_mean = self._eff_24h_buf.mean if self._eff_24h_buf.ready else 0.0

        self._turnover_24h_buf.push(turnover)
        self._disp_24h_buf.push(disp_abs)
        self._eff_24h_buf.push(0.0 if math.isnan(eff) else float(eff))

        self._cur_v_ratio = (turnover / prev_turnover_24h_mean) if prev_turnover_24h_mean > 0 else float("nan")
        self._cur_k_ratio = (disp_abs / prev_disp_24h_mean) if prev_disp_24h_mean > 0 else float("nan")
        self._cur_e_ratio = (eff / prev_eff_24h_mean) if (prev_eff_24h_mean > 0 and not math.isnan(eff)) else float("nan")

        # 4H 极值缓冲 — shift(1): 当前根的 high/low 进缓冲但不参与本根判断
        # 先读取上一轮缓冲的 max/min, 再 push 当前根
        h_max_4h = self._h_4h_buf.max_val() if self._h_4h_buf.ready else float("nan")
        l_min_4h = self._l_4h_buf.min_val() if self._l_4h_buf.ready else float("nan")
        self._h_4h_buf.push(bar.high)
        self._l_4h_buf.push(bar.low)

        # 缩量比
        vol_ratio = float("nan")
        if self._vol_mean_buf.ready and self._vol_mean_buf.mean > 0:
            vol_ratio = bar.volume / self._vol_mean_buf.mean

        # RVR 事件: entity > 4x 24H均值
        is_event = False
        if self._entity_buf.ready and self._entity_buf.mean > 0:
            is_event = amp > self._entity_buf.mean * 4.0

        # 保存当前值
        self._cur_omega = omega
        self._cur_vol_ratio = vol_ratio
        self._cur_kappa_mom5 = kappa_mom5
        self._cur_h_max_4h = h_max_4h
        self._cur_l_min_4h = l_min_4h
        self._cur_is_event = is_event
        self._cur_atr = self._tr_buf.mean if self._tr_buf.ready else float("nan")
        self._cur_adx = adx
        self._cur_pdi = pdi
        self._cur_mdi = mdi
        try:
            s_thr = float(os.environ.get("SIGNAL_TIER_S_OMEGA", "2.0") or 2.0)
        except Exception:
            s_thr = 2.0
        try:
            a_thr = float(os.environ.get("SIGNAL_TIER_A_OMEGA", "1.0") or 1.0)
        except Exception:
            a_thr = 1.0
        if float(self._cur_omega) >= float(s_thr):
            self.signal_tier = "S"
        elif float(self._cur_omega) >= float(a_thr):
            self.signal_tier = "A"
        else:
            self.signal_tier = "B"
        
        # [8502-Elite] ATR 24h 均值计算
        if not math.isnan(self._cur_atr):
            self._atr_history.append(self._cur_atr)
            if len(self._atr_history) >= 24 * 20:  # 20天数据
                self._atr_24h_mean = sum(self._atr_history) / len(self._atr_history)

    # ─────────────────────────────────────────
    # 信号生成 (与回测 gen_signals 完全一致)
    # ─────────────────────────────────────────

    def _check_signal(self, bar: Bar) -> Optional[Side]:
        """检查当前 K 线是否产生交易信号"""

        def _reject(reason: str) -> Optional[Side]:
            self._last_open_block_reason = reason
            logger.info(f"[{self.coin}_V5: ENTRY_REJECTED | Reason: {reason}")
            return None

        def _vpe_reject(reason: str) -> Optional[Side]:
            self._last_open_block_reason = reason
            logger.info(f"[{self.coin}_V5: VPE_REJECTED | Reason: {reason}]")
            return None

        def _check_vpe_gate(touch: str) -> tuple[str, str]:
            if not self._vpe_enabled:
                self._last_vpe_decision = ""
                return "PASS", ""
            if not (self._turnover_24h_buf.ready and self._disp_24h_buf.ready and self._eff_24h_buf.ready):
                self._last_vpe_decision = "VPE_NotReady"
                return "PASS", ""
            v_ratio = float(self._cur_v_ratio)
            k_ratio = float(self._cur_k_ratio)
            e_ratio = float(self._cur_e_ratio)
            if math.isnan(v_ratio) or math.isnan(k_ratio) or math.isnan(e_ratio):
                self._last_vpe_decision = "VPE_NaN"
                return "PASS", ""

            is_up_bar = bool(bar.close >= bar.open and (self._prev_close is None or bar.close >= self._prev_close))
            is_down_bar = bool(bar.close <= bar.open and (self._prev_close is None or bar.close <= self._prev_close))
            surge_active = (
                self._volume_surge_firewall
                and self._turnover_surge_factor > 0
                and self._turnover_surge_consec_req > 0
                and not math.isnan(self._cur_turnover_ratio_20)
                and float(self._cur_turnover_ratio_20) >= float(self._turnover_surge_factor)
                and int(self._turnover_surge_consec) >= int(self._turnover_surge_consec_req)
            )

            if touch == "HIGH":
                if v_ratio >= self._vpe_v_rev_min and k_ratio <= self._vpe_k_rev_max and e_ratio <= self._vpe_e_rev_max:
                    self._last_vpe_decision = "VPE_REVERSE_OK_SHORT"
                    return "PASS", ""
                if (k_ratio >= self._vpe_k_trend_min and e_ratio >= self._vpe_e_trend_min) or (surge_active and is_up_bar):
                    self._last_vpe_decision = "VPE_TREND_EXPANSION_BLOCK_SHORT"
                    rr20 = float(self._cur_turnover_ratio_20) if not math.isnan(self._cur_turnover_ratio_20) else 0.0
                    return (
                        "BLOCK",
                        f"VPE_TREND_EXPANSION: SHORT blocked (v={v_ratio:.2f} k={k_ratio:.2f} e={e_ratio:.2f} rr20={rr20:.2f} consec={self._turnover_surge_consec})",
                    )
                if v_ratio <= self._vpe_v_vac_max and k_ratio >= self._vpe_k_vac_min and e_ratio >= self._vpe_e_vac_min:
                    self._last_vpe_decision = "VPE_VACUUM_WAIT_SHORT"
                    return "WAIT", f"VPE_VACUUM: wait_confirm (v={v_ratio:.2f} k={k_ratio:.2f} e={e_ratio:.2f})"
                self._last_vpe_decision = "VPE_NO_MATCH_HIGH"
                return "PASS", ""

            if touch == "LOW":
                if v_ratio >= self._vpe_v_rev_min and k_ratio <= self._vpe_k_rev_max and e_ratio <= self._vpe_e_rev_max:
                    self._last_vpe_decision = "VPE_REVERSE_OK_LONG"
                    return "PASS", ""
                if (k_ratio >= self._vpe_k_trend_min and e_ratio >= self._vpe_e_trend_min) or (surge_active and is_down_bar):
                    self._last_vpe_decision = "VPE_TREND_EXPANSION_BLOCK_LONG"
                    rr20 = float(self._cur_turnover_ratio_20) if not math.isnan(self._cur_turnover_ratio_20) else 0.0
                    return (
                        "BLOCK",
                        f"VPE_TREND_EXPANSION: LONG blocked (v={v_ratio:.2f} k={k_ratio:.2f} e={e_ratio:.2f} rr20={rr20:.2f} consec={self._turnover_surge_consec})",
                    )
                if v_ratio <= self._vpe_v_vac_max and k_ratio >= self._vpe_k_vac_min and e_ratio >= self._vpe_e_vac_min:
                    self._last_vpe_decision = "VPE_VACUUM_WAIT_LONG"
                    return "WAIT", f"VPE_VACUUM: wait_confirm (v={v_ratio:.2f} k={k_ratio:.2f} e={e_ratio:.2f})"
                self._last_vpe_decision = "VPE_NO_MATCH_LOW"
                return "PASS", ""

            self._last_vpe_decision = "VPE_InvalidTouch"
            return "PASS", ""

        # 冷却期检查
        if self._bar_idx <= self._last_exit_bar + self.cooldown:
            reason = f"Cooldown_Period_Active ({self._bar_idx} <= {self._last_exit_bar + self.cooldown})"
            return _reject(reason)

        # RVR 事件排除
        if self._cur_is_event:
            reason = "RVR_Event_Detected"
            return _reject(reason)

        # Ω 区间过滤
        om = self._cur_omega
        omega_low_eff = float(self.omega_low) * float(self.omega_low_mult)
        omega_high_eff = float(self.omega_high) * float(self.omega_high_mult)
        if math.isnan(om) or om <= omega_low_eff:
            reason = f"Omega_Below_Threshold ({om:.2f} <= {omega_low_eff:.3f})"
            return _reject(reason)
        if omega_high_eff < 900.0 and om >= omega_high_eff:
            reason = f"Omega_Above_Threshold ({om:.2f} >= {omega_high_eff:.3f})"
            return _reject(reason)

        # 缩量过滤
        vr = self._cur_vol_ratio
        if math.isnan(vr) or vr >= self.vol_max:
            reason = f"Volume_Ratio_Too_High ({vr:.2f} >= {self.vol_max})"
            return _reject(reason)

        # 4H 极值有效性
        hm = self._cur_h_max_4h
        lm = self._cur_l_min_4h
        if math.isnan(hm) or math.isnan(lm) or hm <= 0 or lm <= 0:
            reason = "4H_Extrema_Not_Ready"
            return _reject(reason)

        # 4H 边缘触发
        c = bar.close
        alert_high = c >= hm * (1.0 - self.edge_thr)  # 触碰上轨 → short
        alert_low = c <= lm * (1.0 + self.edge_thr)   # 触碰下轨 → long
        symbol_bias = self.get_symbol_bias()
        coin_sym = str(self.coin or "").upper()
        is_btc_symbol = coin_sym in {"BTC", "BTCUSDT"}
        # BTC_MASTER: BTC自身无需被拦截，去掉BUG拦截逻辑
        # if is_btc_symbol:
        #     return _reject("BTC_MASTER_ONLY")
        btc_master = "MASTER_NEUTRAL"
        very_strong_countertrend = False
        if not is_btc_symbol:
            if not BTCDirectionManager.is_master_ready():
                return _reject("BTC_MASTER_NOT_READY")
            btc_master = BTCDirectionManager.get_master_direction()
            try:
                very_strong_countertrend = (
                    om >= 4.5
                    and symbol_bias in {"STRONG_BULLISH", "STRONG_BEARISH"}
                )
            except Exception:
                very_strong_countertrend = False

        if alert_high:
            vpe_action, vpe_reason = _check_vpe_gate("HIGH")
            if vpe_action in {"BLOCK", "WAIT"}:
                return _vpe_reject(vpe_reason)
            if symbol_bias == "STRONG_BULLISH":
                return _reject(f"TrendGate: SHORT blocked by {symbol_bias} (price={c:.4f}, ema50={self._ema_50:.4f}, ema200={self._ema_200:.4f}, slope={self._ema200_slope_pct:.5f})")
            if (not is_btc_symbol) and (not very_strong_countertrend) and btc_master == "MASTER_LONG":
                return _reject("BTCMasterGate:SHORT")
            # V5 Live Stable: 保险丝层阈值调整 (SHORT)
            fuse_adj = DirectionFuse.get_threshold_adjustments(
                "SHORT", om, omega_low_eff, self.edge_thr,
            )
            if fuse_adj["protected"] and not fuse_adj["exempt"]:
                # 收紧 omega_low
                if om < fuse_adj["effective_omega_low"]:
                    reason = (
                        f"FUSE_PROTECT_SHORT: omega={om:.2f} < eff_omega_low={fuse_adj['effective_omega_low']:.2f} "
                        f"(base={fuse_adj['base_omega_low']:.2f}, remaining={int(fuse_adj['remaining_sec'])}s)"
                    )
                    return _reject(reason)
                # 收紧 edge_thr (re-evaluate alert_high)
                eff_edge = fuse_adj["effective_edge_thr"]
                if not (c >= hm * (1.0 - eff_edge)):
                    reason = (
                        f"FUSE_PROTECT_SHORT: edge tightened edge_thr={eff_edge:.4f} "
                        f"(base={fuse_adj['base_edge_thr']:.4f}, remaining={int(fuse_adj['remaining_sec'])}s)"
                    )
                    return _reject(reason)
            if self.use_kappa_filter:
                km = self._cur_kappa_mom5
                if not math.isnan(km) and km > 0:
                    reason = f"Kappa_Filter_Rejected (kappa_mom5={km:.6f} > 0)"
                    return _reject(reason)
            
            # Alpha Override Filter - Check BTC direction conflict
            target_direction = "SHORT"
            override_result = check_alpha_override(
                self.coin,
                target_direction,
                self.edge_thr,
                self.risk_pct,
                target_omega=self._cur_omega,
                target_omega_mean=1.5  # 简化: 使用固定均值
            )
            
            if not override_result.get("allowed", True):
                reason = override_result["reason"]
                self._last_open_block_reason = reason
                logger.warning(f"[{self.coin}_V5: ENTRY_BLOCKED | {reason}")
                return None
            
            if override_result["triggered"]:
                # Apply adjusted edge threshold
                adjusted_edge = override_result["adjusted_edge"]
                alert_high = c >= hm * (1.0 - adjusted_edge)
                reason = override_result["reason"]
                logger.info(f"[{self.coin}_V5: ALPHA_OVERRIDE | {reason}")
                logger.info(f"[{self.coin}_V5: ALPHA_OVERRIDE | Edge: {self.edge_thr:.4f} -> {adjusted_edge:.4f}, Risk: {self.risk_pct:.2%} -> {override_result['adjusted_risk']:.2%}")
                
                if not alert_high:
                    # Signal blocked by Alpha Override
                    reason = f"Alpha_Override_Blocked: {reason}"
                    self._last_open_block_reason = reason
                    return _reject(reason)

                # Signal adjusted but still valid - log the adjustment
                self._alpha_override_adjusted = override_result
            self._last_open_block_reason = ""
            return Side.SHORT
        
        elif alert_low:
            vpe_action, vpe_reason = _check_vpe_gate("LOW")
            if vpe_action in {"BLOCK", "WAIT"}:
                return _vpe_reject(vpe_reason)
            if symbol_bias == "STRONG_BEARISH":
                return _reject(f"TrendGate: LONG blocked by {symbol_bias} (price={c:.4f}, ema50={self._ema_50:.4f}, ema200={self._ema_200:.4f}, slope={self._ema200_slope_pct:.5f})")
            if (not is_btc_symbol) and (not very_strong_countertrend) and btc_master == "MASTER_SHORT":
                return _reject("BTCMasterGate:LONG")
            # V5 Live Stable: 保险丝层阈值调整 (LONG)
            fuse_adj = DirectionFuse.get_threshold_adjustments(
                "LONG", om, omega_low_eff, self.edge_thr,
            )
            if fuse_adj["protected"] and not fuse_adj["exempt"]:
                if om < fuse_adj["effective_omega_low"]:
                    reason = (
                        f"FUSE_PROTECT_LONG: omega={om:.2f} < eff_omega_low={fuse_adj['effective_omega_low']:.2f} "
                        f"(base={fuse_adj['base_omega_low']:.2f}, remaining={int(fuse_adj['remaining_sec'])}s)"
                    )
                    return _reject(reason)
                eff_edge = fuse_adj["effective_edge_thr"]
                if not (c <= lm * (1.0 + eff_edge)):
                    reason = (
                        f"FUSE_PROTECT_LONG: edge tightened edge_thr={eff_edge:.4f} "
                        f"(base={fuse_adj['base_edge_thr']:.4f}, remaining={int(fuse_adj['remaining_sec'])}s)"
                    )
                    return _reject(reason)
            if self.use_kappa_filter:
                km = self._cur_kappa_mom5
                if not math.isnan(km) and km < 0:
                    reason = f"Kappa_Filter_Rejected (kappa_mom5={km:.6f} < 0)"
                    return _reject(reason)
            
            # Alpha Override Filter - Check BTC direction conflict
            target_direction = "LONG"
            override_result = check_alpha_override(
                self.coin,
                target_direction,
                self.edge_thr,
                self.risk_pct,
                target_omega=self._cur_omega,
                target_omega_mean=1.5  # 简化: 使用固定均值
            )
            
            if not override_result.get("allowed", True):
                reason = override_result["reason"]
                self._last_open_block_reason = reason
                logger.warning(f"[{self.coin}_V5: ENTRY_BLOCKED | {reason}")
                return None
            
            if override_result["triggered"]:
                # Apply adjusted edge threshold
                adjusted_edge = override_result["adjusted_edge"]
                alert_low = c <= lm * (1.0 + adjusted_edge)
                reason = override_result["reason"]
                logger.info(f"[{self.coin}_V5: ALPHA_OVERRIDE | {reason}")
                logger.info(f"[{self.coin}_V5: ALPHA_OVERRIDE | Edge: {self.edge_thr:.4f} -> {adjusted_edge:.4f}, Risk: {self.risk_pct:.2%} -> {override_result['adjusted_risk']:.2%}")
                
                if not alert_low:
                    # Signal blocked by Alpha Override
                    reason = f"Alpha_Override_Blocked: {reason}"
                    self._last_open_block_reason = reason
                    return _reject(reason)
                
                # Signal adjusted but still valid - log the adjustment
                self._alpha_override_adjusted = override_result
            self._last_open_block_reason = ""
            return Side.LONG

        # 没有触碰边缘
        reason = "No_Edge_Trigger"
        return _reject(reason)

    def _try_open(self, bar: Bar, side: Optional[Side] = None) -> Optional[TradeEvent]:
        """尝试开仓"""
        if self._position is not None:
            self._last_open_attempt_bar = self._bar_idx
            self._last_open_block_reason = "AlreadyHasPosition"
            return None

        time_since_flatten = time.time() - self._last_flatten_ts
        if self._force_flatten_pending and time_since_flatten >= 10.0:
            self._force_flatten_pending = False
        if self._force_flatten_pending or time_since_flatten < 10.0:
            if self._force_flatten_pending:
                logger.warning(f"[{self.coin}] Blocked: force_flatten pending")
                self._last_open_attempt_bar = self._bar_idx
                self._last_open_block_reason = "ForceFlattenPending"
            else:
                remaining = int(10.0 - time_since_flatten)
                logger.warning(f"[{self.coin}] Blocked: %ds cooldown since last flatten", remaining)
                self._last_open_attempt_bar = self._bar_idx
                self._last_open_block_reason = f"FlattenCooldown({remaining}s)"
            return None

        if side is None:
            side = self._pending_signal_side
        if side is None:
            self._last_open_attempt_bar = self._bar_idx
            self._last_open_block_reason = "NoSide"
            return None

        atr = self._cur_atr
        if math.isnan(atr):
            self._last_open_attempt_bar = self._bar_idx
            self._last_open_block_reason = "ATR_NotReady"
            return None

        ep_raw = bar.open  # 入场价取开盘价 (与回测一致)
        sd = atr * self.atr_sl
        if sd < 1e-12 or ep_raw < 1e-12:
            self._last_open_attempt_bar = self._bar_idx
            if ep_raw < 1e-12:
                self._last_open_block_reason = f"EntryPriceInvalid(ep_raw={ep_raw})"
            else:
                self._last_open_block_reason = f"StopDistanceTooSmall(sd={sd})"
            return None

        # 冷却期检查
        if self._bar_idx <= self._last_exit_bar + self.cooldown:
            self._last_open_attempt_bar = self._bar_idx
            self._last_open_block_reason = f"Cooldown_Period_Active ({self._bar_idx} <= {self._last_exit_bar + self.cooldown})"
            return None

        # Entry cost
        if side == Side.LONG:
            ep = ep_raw * (1.0 + self.cost_per_side)
            sl = ep - sd
        else:
            ep = ep_raw * (1.0 - self.cost_per_side)
            sl = ep + sd
        
        sl, zero_liq_sl, current_max_loss_pct, stop_adjusted = self.calibrate_stop_loss(ep, side, sl)
        if stop_adjusted:
            logger.info(
                f"[ZERO_LIQUIDATION_CALIBRATED] {self.coin} {side.value}: SL calibrated to dynamic margin line at {sl:.4f} (price_risk_cap={self.max_price_risk:.2%}, margin_loss_cap={current_max_loss_pct:.2%}, lev={self._effective_leverage():.0f}x)"
            )

        zero_liq_sl_price = zero_liq_sl

        # 创建持仓 (清除 alpha override 状态，避免污染下次开仓)
        override_risk = self._alpha_override_adjusted["adjusted_risk"] if self._alpha_override_adjusted else self.risk_pct
        self._alpha_override_adjusted = None
        self._position = OpenPosition(
            side=side,
            entry_bar=self._bar_idx,
            entry_price=ep,
            entry_price_raw=ep_raw,
            stop_loss=sl,
            initial_stop_loss=sl,
            risk_distance=sd,
            best_r=0.0,
            cost_per_side=self.cost_per_side,
            entry_time=bar.timestamp,
            confirmed=False,
            stop_stage=0,
            last_stop_update_bar=-1,
            stage3_anchor_high=ep_raw,
            stage3_anchor_low=ep_raw,
        )

        target_leverage = int(self._effective_leverage() or 0.0)
        try:
            target_notional_usd = float(os.environ.get("MAX_NOTIONAL_USD_PER_TRADE", "0") or 0.0)
        except Exception:
            target_notional_usd = 0.0

        return TradeEvent(
            event=EventType.OPEN_LONG if side == Side.LONG else EventType.OPEN_SHORT,
            coin=self.coin,
            timestamp=bar.timestamp,
            bar_index=self._bar_idx,
            side=side,
            signal_tier=str(getattr(self, "signal_tier", "") or ""),
            entry_price=round(ep, 8),
            entry_price_raw=round(ep_raw, 8),
            stop_loss=round(sl, 8),
            risk_distance=round(sd, 8),
            atr_value=round(atr, 8),
            position_risk_pct=override_risk,
            target_leverage=target_leverage,
            target_notional_usd=target_notional_usd,
            target_quantity=0.0,
            sizing_mode="strategy_notional" if target_notional_usd > 0 else "risk_pct",
            instruction_source="v4_live_trader",
            omega=round(self._cur_omega, 4) if not math.isnan(self._cur_omega) else 0.0,
            vol_ratio=round(self._cur_vol_ratio, 4) if not math.isnan(self._cur_vol_ratio) else 0.0,
            kappa_mom5=round(self._cur_kappa_mom5, 6),
            zero_liquidation_sl=round(zero_liq_sl_price, 8),
        )

    # ─────────────────────────────────────────
    # 持仓管理 (与回测 bt_v4 出场逻辑完全一致)
    # ─────────────────────────────────────────

    def _manage_position(self, bar: Bar) -> list[TradeEvent]:
        """管理活跃持仓: 止损/追踪止损/止盈/超时"""
        pos = self._position
        if pos is None:
            return []
        if not getattr(pos, "confirmed", True):
            return []

        # V5 Live Stable: 每 bar 更新保险丝 MAE (失败判定)
        try:
            DirectionFuse.update_mae(self.coin, float(bar.high), float(bar.low))
        except Exception as _e:
            logger.warning(f"[FUSE] update_mae failed for {self.coin}: {_e}")

        events: list[TradeEvent] = []
        sd = pos.risk_distance
        ep = pos.entry_price
        hold_bars = self._bar_idx - pos.entry_bar
        gear_enabled = str(getattr(self, "profit_protect_mode", "") or "").strip().lower() == "gear_lock_profit"
        
        # ─────────────────────────────────────────
        # Zero-Liquidation: 每秒检查保证金亏损
        # 如果保证金亏损达到70%，立即市价平仓
        # ─────────────────────────────────────────
        now_ts = float(bar.timestamp) / 1000.0
        if now_ts - self._last_liquidation_check_ts >= 1.0:
            self._last_liquidation_check_ts = now_ts
            
            # 计算当前浮动盈亏 (R-multiple)
            if pos.side == Side.LONG:
                pnl_r = (bar.close - ep) / sd
            else:
                pnl_r = (ep - bar.close) / sd

            if (pnl_r < 0) and self.live_leverage > 0 and ep > 0:
                ml0 = abs(float(bar.close) - float(ep)) * float(self.live_leverage) / float(ep)
                if ml0 >= 0.50:
                    if pos.side == Side.LONG:
                        worst = float(getattr(pos, "hermes_deep_worst_price", 0.0) or 0.0)
                        worst = float(bar.close) if worst <= 0 else min(worst, float(bar.close))
                        pos.hermes_deep_worst_price = worst
                        if worst > 0 and float(bar.close) >= worst * 1.15:
                            pos.hermes_audit_last_step_pct = 0.0
                            pos.hermes_audit_last_ts = 0.0
                            pos.hermes_deep_worst_price = 0.0
                    else:
                        worst = float(getattr(pos, "hermes_deep_worst_price", 0.0) or 0.0)
                        worst = float(bar.close) if worst <= 0 else max(worst, float(bar.close))
                        pos.hermes_deep_worst_price = worst
                        if worst > 0 and float(bar.close) <= worst * (1.0 - 0.15):
                            pos.hermes_audit_last_step_pct = 0.0
                            pos.hermes_audit_last_ts = 0.0
                            pos.hermes_deep_worst_price = 0.0

            if (pnl_r < 0) and (not getattr(pos, "hermes_audit_pending_id", "")):
                try:
                    from engine.hermes_stoploss_audit import maybe_stoploss_audit

                    lev0 = float(self.live_leverage or 0.0)
                    bar_ts_ms = int(float(bar.timestamp or 0.0))
                    btc_state = BTCDirectionManager.get_instance()
                    symbol_bias0 = self.get_symbol_bias()
                    step_dec = maybe_stoploss_audit(
                        coin=str(self.coin or ""),
                        side=str(pos.side.value if hasattr(pos.side, "value") else pos.side),
                        pos_id=f"{self.coin}:{int(pos.entry_bar)}:{int(pos.entry_time or 0.0)}",
                        entry_price=float(ep),
                        mark_price=float(bar.close),
                        stop_loss=float(pos.stop_loss),
                        initial_stop_loss=float(getattr(pos, "initial_stop_loss", 0.0) or pos.stop_loss),
                        best_r=float(getattr(pos, "best_r", 0.0) or 0.0),
                        best_gain_pct=float(getattr(pos, "best_gain_pct", 0.0) or 0.0),
                        hold_bars=int(hold_bars),
                        bar_ts_ms=bar_ts_ms,
                        now_ts=float(now_ts),
                        leverage=lev0,
                        last_step_pct=float(getattr(pos, "hermes_audit_last_step_pct", 0.0) or 0.0),
                        last_audit_ts=float(getattr(pos, "hermes_audit_last_ts", 0.0) or 0.0),
                        policy_llm_enabled=str(os.environ.get("V5_HERMES_STOPLOSS_USE_LLM", "0") or "0").strip().lower() in {"1", "true", "yes", "y", "on"},
                        snapshot_extra={
                            "btc_trend_bias": str(BTCDirectionManager.get_trend_bias() or "FLAT"),
                            "btc_price": float(getattr(btc_state, "price", 0.0) or 0.0),
                            "btc_ema_50": float(getattr(btc_state, "ema_50", 0.0) or 0.0),
                            "btc_ema_200": float(getattr(btc_state, "ema_200", 0.0) or 0.0),
                            "btc_omega": float(getattr(btc_state, "omega", 0.0) or 0.0),
                            "btc_vol_ratio": float(getattr(btc_state, "vol_ratio", 0.0) or 0.0),
                            "symbol_bias": str(symbol_bias0 or "FLAT"),
                            "omega": float(self._cur_omega or 0.0),
                            "vol_ratio": float(self._cur_vol_ratio or 0.0),
                            "h_max_4h": float(self._cur_h_max_4h or 0.0),
                            "l_min_4h": float(self._cur_l_min_4h or 0.0),
                        },
                    )
                except Exception:
                    step_dec = None

                if step_dec is not None:
                    pos.hermes_audit_last_step_pct = float(step_dec.step_pct)
                    pos.hermes_audit_last_ts = float(now_ts)
                    pos.hermes_audit_last_bar = int(self._bar_idx)
                    pos.hermes_last_decision = str(step_dec.decision)
                    pos.hermes_last_score = float(step_dec.score)
                    pos.hermes_last_reason = str(step_dec.reason or "")
                    pos.hermes_last_tighten_pct = float(step_dec.tighten_pct or 0.0)
                    pos.hermes_stop_state = "B_ASSESSING"

                    if str(step_dec.decision).upper() == "EXIT":
                        close_price = float(bar.close)
                        pr = float(pnl_r) - (ep * self.cost_per_side / sd)
                        evt = self._close_event(bar, EventType.CLOSE_LOGIC_KILL, close_price, pr, hold_bars)
                        evt.instruction_source = "hermes_stoploss"
                        evt.audit_id = str(step_dec.audit_id)
                        evt.audit_score = float(step_dec.score)
                        evt.audit_decision = str(step_dec.decision)
                        evt.audit_step_pct = float(step_dec.step_pct)
                        evt.audit_reason = str(step_dec.reason or "")
                        events.append(evt)
                        return events

                    if str(step_dec.decision).upper() == "TIGHTEN":
                        tp = float(step_dec.tighten_pct or 0.0)
                        tp = tp if 0.0 < tp < 0.2 else 0.03
                        if pos.side == Side.LONG:
                            new_stop = max(float(pos.stop_loss), float(bar.close) * (1.0 - tp))
                            if new_stop > float(pos.stop_loss) + 1e-12:
                                pos.stop_loss = new_stop
                                pos.hermes_audit_pending_id = str(step_dec.audit_id)
                                events.append(TradeEvent(
                                    event=EventType.TRAIL_UPDATE,
                                    coin=self.coin,
                                    timestamp=bar.timestamp,
                                    bar_index=self._bar_idx,
                                    side=pos.side,
                                    new_trail_stop=round(new_stop, 8),
                                    best_r=round(pos.best_r, 4),
                                    instruction_source="hermes_stoploss",
                                    audit_id=str(step_dec.audit_id),
                                    audit_score=float(step_dec.score),
                                    audit_decision=str(step_dec.decision),
                                    audit_step_pct=float(step_dec.step_pct),
                                    audit_reason=str(step_dec.reason or ""),
                                ))
                        else:
                            new_stop = min(float(pos.stop_loss), float(bar.close) * (1.0 + tp))
                            if new_stop < float(pos.stop_loss) - 1e-12:
                                pos.stop_loss = new_stop
                                pos.hermes_audit_pending_id = str(step_dec.audit_id)
                                events.append(TradeEvent(
                                    event=EventType.TRAIL_UPDATE,
                                    coin=self.coin,
                                    timestamp=bar.timestamp,
                                    bar_index=self._bar_idx,
                                    side=pos.side,
                                    new_trail_stop=round(new_stop, 8),
                                    best_r=round(pos.best_r, 4),
                                    instruction_source="hermes_stoploss",
                                    audit_id=str(step_dec.audit_id),
                                    audit_score=float(step_dec.score),
                                    audit_decision=str(step_dec.decision),
                                    audit_step_pct=float(step_dec.step_pct),
                                    audit_reason=str(step_dec.reason or ""),
                                ))
            
            # 70%保证金亏损检测 (基于实际杠杆)
            # 价格变动超过 entry * 0.7 / leverage 时触发
            if self.live_leverage > 0:
                price_move = abs(bar.close - ep)
                max_move = self.get_margin_loss_distance(ep, self.live_leverage)
                margin_breached = price_move >= max_move and pnl_r < 0
            else:
                max_move = self.get_margin_loss_distance(ep)
                margin_breached = abs(bar.close - ep) >= max_move and pnl_r < 0 if max_move > 0 else False
            
            if margin_breached:
                close_price = bar.close
                pr = pnl_r - (ep * self.cost_per_side / sd)  # 扣除成本
                current_max_loss_pct = self.get_current_max_loss_pct(self.live_leverage if self.live_leverage > 0 else None)
                
                logger.warning(f"[ZERO_LIQUIDATION] {self.coin} margin loss >= dynamic cap ({current_max_loss_pct:.2%}), FORCE CLOSE at {close_price:.4f}, PnL_R={pnl_r:.4f}")
                
                events.append(self._close_event(
                    bar, EventType.CLOSE_STOP, close_price, pr, hold_bars,
                ))
                return events
        
        # ─────────────────────────────────────────
        # 超时平仓: 持仓超过 max_hold_bars 根K线，市价平仓
        # ─────────────────────────────────────────
        if (not gear_enabled) and self.max_hold_bars > 0 and hold_bars >= self.max_hold_bars:
            close_price = bar.close
            if pos.side == Side.LONG:
                pr = (close_price - ep) / sd
            else:
                pr = (ep - close_price) / sd
            exit_cost_r = ep * pos.cost_per_side / sd
            pr -= exit_cost_r
            logger.warning(f"[CLOSE_TIMEOUT] {self.coin} held {hold_bars} bars >= max_hold={self.max_hold_bars}, FORCE CLOSE at {close_price:.4f}, R={pr:.4f}")
            events.append(self._close_event(bar, EventType.CLOSE_TIMEOUT, close_price, pr, hold_bars))
            return events
        
        # 退出状态监视器
        if pos.side == Side.LONG:
            # 计算距离下个止盈点的价格差
            target_1r = ep + sd
            price_diff_to_target = target_1r - bar.close
            # 计算当前利润回撤百分比
            current_hwm_drawdown = 0.0
            if pos.best_r > 0:
                current_r = (bar.close - ep) / sd
                current_hwm_drawdown = ((pos.best_r - current_r) / pos.best_r * 100) if pos.best_r > 0 else 0.0
        else:
            # 计算距离下个止盈点的价格差
            target_1r = ep - sd
            price_diff_to_target = bar.close - target_1r
            # 计算当前利润回撤百分比
            current_hwm_drawdown = 0.0
            if pos.best_r > 0:
                current_r = (ep - bar.close) / sd
                current_hwm_drawdown = ((pos.best_r - current_r) / pos.best_r * 100) if pos.best_r > 0 else 0.0
        
        # 输出退出状态监视器 (含 ATR 自适应信息)
        relative_atr = self._cur_atr / self._atr_24h_mean if self._atr_24h_mean > 0 and not math.isnan(self._cur_atr) else 1.0
        logger.info(f"[Active] {self.coin}_V5: HOLDING | ROI={pos.best_r:.2f} | ATR={relative_atr:.2f} | Target_1.0R: {target_1r:.2f}")

        # ───────────────────────────────────────────────────────────────────────
        # GHOST_GUARD 防御模式: 精准止损 (严禁粗暴平仓)
        # ───────────────────────────────────────────────────────────────────────
        # 获取当前 Omega
        current_omega = self._cur_omega
        
        # 记录 Omega 历史
        if current_omega > 0 and not math.isnan(current_omega):
            self._omega_history.append(current_omega)
        
        # 计算相对强度 (与 BTC 对比)
        btc_direction = BTCDirectionManager.get_position()  # LONG, SHORT, NONE
        btc_omega = BTCDirectionManager.get_instance().omega
        
        # 计算相对强弱
        relative_strength = 0.0
        if btc_omega > 0 and current_omega > 0:
            relative_strength = current_omega / btc_omega
        
        # 计算当前盈亏 (R-multiple)
        if pos.side == Side.LONG:
            current_r = (bar.close - ep) / sd if sd > 0 else 0.0
        else:
            current_r = (ep - bar.close) / sd if sd > 0 else 0.0
        
        # 检测背离: 大哥反向而我们有持仓
        if btc_direction in {"LONG", "SHORT"} and self._bar_idx > pos.entry_bar + 3:
            pos_is_long = pos.side == Side.LONG
            btc_is_long = btc_direction == "LONG"
            
            # 检测方向背离 (大哥做空，我们做多，或反之)
            has_divergence = (pos_is_long and not btc_is_long) or (not pos_is_long and btc_is_long)
            
            if has_divergence:
                # 规则 3: 强者恒强豁免 - Omega > 门槛 维持原有大波段
                # [极端背离增强] RS > 1.2 时提高豁免门槛: 币种动能比BTC还强=更危险
                omega_exempt_thr = 1.5
                if relative_strength > 1.2:
                    omega_exempt_thr = 2.0
                    logger.warning(f"[GHOST_GUARD] {self.coin} EXTREME_DIVERGENCE: RS={relative_strength:.2f}>1.2, omega_exempt raised to {omega_exempt_thr:.1f}")
                
                if current_omega >= omega_exempt_thr:
                    logger.info(f"[GHOST_GUARD] {self.coin} OMEGA_EXEMPT: omega={current_omega:.2f} >= {omega_exempt_thr:.1f}, keeping original logic")
                    pos.divergence_detected = False
                    pos.divergence_bars_count = 0
                else:
                    # 背离持续计数
                    pos.divergence_detected = True
                    pos.divergence_bars_count += 1
                    
                    # 规则 1: 亏损保护先行 - 负收益立即止损
                    if current_r < 0:
                        # IMMEDIATE_EXIT: 立即市价平仓，不等 ATR
                        close_price = bar.close
                        pr = current_r - (ep * self.cost_per_side / sd)
                        logger.warning(f"[GHOST_GUARD] {self.coin} IMMEDIATE_EXIT: divergence + negative_pnl={current_r:.4f}R, closing at {close_price:.4f}")
                        events.append(self._close_event(
                            bar, EventType.CLOSE_STOP, close_price, pr, hold_bars,
                        ))
                        return events
                    
                    # 规则 2: 盈利单『贴身锁利』 - 正收益压缩追踪
                    elif current_r > 0:
                        # 压缩 trailing_step 至 0.05R
                        ultra_tight_step = 0.05
                        
                        if pos.best_r >= ultra_tight_step:
                            if pos.side == Side.LONG:
                                new_tsl = ep + (pos.best_r - ultra_tight_step) * sd
                            else:
                                new_tsl = ep - (pos.best_r - ultra_tight_step) * sd
                            
                            # 只收紧，不回撤
                            if pos.side == Side.LONG and new_tsl > pos.stop_loss:
                                pos.stop_loss = new_tsl
                                events.append(TradeEvent(
                                    event=EventType.TRAIL_UPDATE,
                                    coin=self.coin,
                                    timestamp=bar.timestamp,
                                    bar_index=self._bar_idx,
                                    side=pos.side,
                                    new_trail_stop=round(new_tsl, 8),
                                    best_r=round(pos.best_r, 4),
                                ))
                                logger.warning(f"[GHOST_GUARD] {self.coin} TIGHT_LOCK: divergence + positive_pnl={current_r:.4f}R, ultra tight stop at {new_tsl:.4f}")
                            elif pos.side == Side.SHORT and new_tsl < pos.stop_loss:
                                pos.stop_loss = new_tsl
                                events.append(TradeEvent(
                                    event=EventType.TRAIL_UPDATE,
                                    coin=self.coin,
                                    timestamp=bar.timestamp,
                                    bar_index=self._bar_idx,
                                    side=pos.side,
                                    new_trail_stop=round(new_tsl, 8),
                                    best_r=round(pos.best_r, 4),
                                ))
                                logger.warning(f"[GHOST_GUARD] {self.coin} TIGHT_LOCK: divergence + positive_pnl={current_r:.4f}R, ultra tight stop at {new_tsl:.4f}")
            else:
                # 背离消失，重置状态
                if pos.divergence_detected:
                    logger.info(f"[GHOST_GUARD] {self.coin} divergence resolved, resetting guard mode")
                pos.divergence_detected = False
                pos.divergence_bars_count = 0
        
        # ───────────────────────────────────────────────────────────────────────
        # [LOGIC_KILL] 逻辑失效止损: 均值回归前提破产
        # SHORT 基于"价格触碰4H高点，应回落" → 若站稳上轨0.5%+动能增强 → 逻辑失效
        # LONG 基于"价格触碰4H低点，应反弹" → 若跌穿下轨0.5%+动能增强 → 逻辑失效
        # 预期损失: 15%-30% (远好于等到80%硬止损)
        # ───────────────────────────────────────────────────────────────────────
        _LOGIC_KILL_BREAK_PCT = 0.005  # 站稳阈值: 突破上/下轨 0.5%
        
        if hold_bars >= 3:  # 至少3根bar确认 (避免毛刺误杀)
            h_max = self._cur_h_max_4h
            l_min = self._cur_l_min_4h
            logic_killed = False
            kill_detail = ""
            
            if (pos.side == Side.SHORT
                    and not math.isnan(h_max) and h_max > 0
                    and bar.close > h_max * (1 + _LOGIC_KILL_BREAK_PCT)
                    and not math.isnan(current_omega) and current_omega > 1.0):
                logic_killed = True
                kill_detail = (f"SHORT invalidated: price={bar.close:.4f} > upper_rail={h_max:.4f}*{1+_LOGIC_KILL_BREAK_PCT}="
                               f"{h_max*(1+_LOGIC_KILL_BREAK_PCT):.4f}, omega={current_omega:.2f}")
            elif (pos.side == Side.LONG
                      and not math.isnan(l_min) and l_min > 0
                      and bar.close < l_min * (1 - _LOGIC_KILL_BREAK_PCT)
                      and not math.isnan(current_omega) and current_omega > 1.0):
                logic_killed = True
                kill_detail = (f"LONG invalidated: price={bar.close:.4f} < lower_rail={l_min:.4f}*{1-_LOGIC_KILL_BREAK_PCT}="
                               f"{l_min*(1-_LOGIC_KILL_BREAK_PCT):.4f}, omega={current_omega:.2f}")
            
            if logic_killed:
                close_price = bar.close
                pr = current_r - (ep * self.cost_per_side / sd)
                logger.warning(f"[LOGIC_KILL] {self.coin} {kill_detail}, R={pr:.4f}")
                events.append(self._close_event(
                    bar, EventType.CLOSE_LOGIC_KILL, close_price, pr, hold_bars,
                ))
                return events
        
        # ───────────────────────────────────────────────────────────────────────
        # [TIME_DECAY] 时间成本止损: 持仓超12小时 + ROI低迷 → 清理平庸单
        # 均值回归赌的是"爆发后的快速回落"，12小时还在成本区摩擦 = 逻辑失效
        # 预期损失: ±5% (接近保本)
        # ───────────────────────────────────────────────────────────────────────
        _TIME_DECAY_BARS = 240   # 12小时 = 240根3分钟K线
        _TIME_DECAY_R_THR = 0.3  # ROI在 ±0.3R 内 = "平庸单"
        
        if (not gear_enabled) and hold_bars >= _TIME_DECAY_BARS and abs(current_r) < _TIME_DECAY_R_THR:
            close_price = bar.close
            pr = current_r - (ep * self.cost_per_side / sd)
            logger.warning(
                "[TIME_DECAY] %s Stale position: %d bars (>%d), ROI=%.4fR within ±%.1fR, cleaning up",
                self.coin, hold_bars, _TIME_DECAY_BARS, current_r, _TIME_DECAY_R_THR
            )
            events.append(self._close_event(
                bar, EventType.CLOSE_TIME_DECAY, close_price, pr, hold_bars,
            ))
            return events
        
# ───────────────────────────────────────────────────────────────────────
# [8502-Elite V6] 多维度反转平仓 (Smart_Reverse_Exit)
# BTC 信号与持仓方向相反时，根据 ROI 分类处理
        # 趋势偏见过滤器增强: 同时考虑BTC持仓方向和EMA趋势偏见
        # ───────────────────────────────────────────────────────────────────────
        
        # 获取BTC趋势偏见
        trend_bias = BTCDirectionManager.get_trend_bias()
        btc_state = BTCDirectionManager.get_instance()
        btc_ema = btc_state.ema_200
        btc_ema_50 = btc_state.ema_50
        btc_omega = btc_state.omega
        btc_vol_ratio = btc_state.vol_ratio
        symbol_bias = self.get_symbol_bias()
        
        # 判断反转信号：持仓方向与BTC持仓相反 OR 持仓方向与趋势偏见相反
        pos_is_long = pos.side == Side.LONG
        btc_is_long = btc_direction == "LONG"
        
        # BTC持仓方向反转
        position_reversal = (pos_is_long and not btc_is_long) or (not pos_is_long and btc_is_long)
        
        # 趋势偏见反转 (新增强化)
        trend_reversal = False
        if trend_bias == "BULLISH" and not pos_is_long:
            # 牛市趋势中持有空单 → 趋势反转信号
            trend_reversal = True
            logger.warning(f"[8502_TREND_REVERSAL] {self.coin} SHORT in BULLISH trend (EMA200={btc_ema:.2f})")
        elif trend_bias == "BEARISH" and pos_is_long:
            # 熊市趋势中持有多单 → 趋势反转信号
            trend_reversal = True
            logger.warning(f"[8502_TREND_REVERSAL] {self.coin} LONG in BEARISH trend (EMA200={btc_ema:.2f})")
        
        # 任一反转信号触发
        btc_reversal = position_reversal or trend_reversal
        btc_noise_confirmed = False
        if pos_is_long:
            btc_noise_confirmed = (
                btc_vol_ratio >= 1.15
                and btc_ema > 0
                and btc_ema_50 > 0
                and btc_state.price > 0
                and btc_state.price < btc_ema_50
                and btc_ema_50 < btc_ema
            )
        else:
            btc_noise_confirmed = (
                btc_vol_ratio >= 1.15
                and btc_ema > 0
                and btc_ema_50 > 0
                and btc_state.price > 0
                and btc_state.price > btc_ema_50
                and btc_ema_50 > btc_ema
            )
        
        if btc_direction in {"LONG", "SHORT"} or trend_bias != "FLAT":
            if btc_reversal and not btc_noise_confirmed:
                logger.info(
                    "[8502_V6] %s BTC reversal ignored as noise: btc_dir=%s trend=%s vol_ratio=%.2f price=%.2f ema50=%.2f ema200=%.2f",
                    self.coin,
                    btc_direction,
                    trend_bias,
                    btc_vol_ratio,
                    btc_state.price,
                    btc_ema_50,
                    btc_ema,
                )
            elif btc_reversal and symbol_bias in {"STRONG_BULLISH", "STRONG_BEARISH"}:
                logger.info(
                    "[8502_V6] %s BTC reversal exempted by strong symbol trend: %s",
                    self.coin,
                    symbol_bias,
                )
            elif btc_reversal and not pos.btc_reversal_reduced:
                close_price = bar.close
                close_ratio = 1.0
                
                # ROI > 100%: 触发 70% 止盈，30% 改为 0.2R 追踪
                if current_r > 1.0:
                    close_ratio = 0.7
                    pr = current_r * close_ratio - (ep * pos.cost_per_side / sd) * close_ratio if sd > 0 else current_r * close_ratio
                    logger.warning(f"[8502_V6] {self.coin} BTC reversal + ROI={current_r:.2f}>100%, CLOSE 70%, tight_track 30%")
                    # 收紧追踪到 0.2R
                    pos.stop_loss = ep + (current_r - 0.2) * sd if pos.side == Side.LONG else ep - (current_r - 0.2) * sd
                
                # 50% < ROI <= 100%: 触发 50% 减仓，SL 移至保本
                elif current_r > 0.5:
                    close_ratio = 0.5
                    pr = current_r * close_ratio - (ep * pos.cost_per_side / sd) * close_ratio if sd > 0 else current_r * close_ratio
                    logger.warning(f"[8502_V6] {self.coin} BTC reversal + 50%<ROI={current_r:.2f}<=100%, CLOSE 50%, SL to entry")
                    # SL 移到保本
                    pos.stop_loss = ep
                
                # 0% < ROI <= 50% (盈利但未达标): 收紧止损到保本，不平仓
                elif current_r > 0:
                    logger.warning(f"[8502_V6] {self.coin} BTC reversal + ROI={current_r:.2f}>0%, tighten SL to break-even (no close)")
                    # SL 移到保本，让盈利单独立发展
                    pos.stop_loss = ep
                    pos.btc_reversal_reduced = True
                    return events
                
                # ROI <= 0 (含亏损): 全部平仓
                else:
                    close_ratio = 0.5
                    pr = current_r * close_ratio - (ep * pos.cost_per_side / sd) * close_ratio if sd > 0 else current_r * close_ratio
                    if pos.side == Side.LONG:
                        pos.stop_loss = max(pos.stop_loss, ep)
                    else:
                        pos.stop_loss = min(pos.stop_loss, ep)
                    logger.warning(f"[8502_V6] {self.coin} BTC reversal + ROI={current_r:.2f}<=0%, CLOSE 50%, SL tightened")
                
                if close_ratio < 1.0:
                    events.append(TradeEvent(
                        event=EventType.REDUCE_BTC_REVERSAL,
                        coin=self.coin,
                        timestamp=bar.timestamp,
                        bar_index=self._bar_idx,
                        side=pos.side,
                        entry_price=round(pos.entry_price, 8),
                        close_price=round(close_price, 8),
                        pnl_r=round(pr, 4),
                        hold_bars=hold_bars,
                        best_r=round(pos.best_r, 4),
                        stop_loss=round(pos.stop_loss, 8),
                        risk_distance=round(pos.risk_distance, 8),
                        close_ratio=close_ratio,
                    ))
                    pos.btc_reversal_reduced = True
                    return events
        
        # [P0] 逆势单保本收紧：每根bar持续检查
        if trend_bias == "BULLISH" and pos.side == Side.SHORT:
            if pos.stop_loss > pos.entry_price:
                pos.stop_loss = pos.entry_price
                logger.warning("[COUNTER_TREND] %s SHORT in BULLISH trend, tightened to break-even: %.4f",
                               self.coin, pos.stop_loss)
        elif trend_bias == "BEARISH" and pos.side == Side.LONG:
            if pos.stop_loss < pos.entry_price:
                pos.stop_loss = pos.entry_price
                logger.warning("[COUNTER_TREND] %s LONG in BEARISH trend, tightened to break-even: %.4f",
                               self.coin, pos.stop_loss)
        
        # 1. 硬止损检查
        if pos.side == Side.LONG:
            if bar.low <= pos.stop_loss:
                pr = max(pos.best_r - self.trail_step, 0.0) if pos.best_r > 0 else -1.0
                exit_cost_r = ep * pos.cost_per_side / sd
                pr -= exit_cost_r
                events.append(self._close_event(
                    bar, EventType.CLOSE_TRAIL if pos.best_r >= self.trail_step else EventType.CLOSE_STOP,
                    pos.stop_loss, pr, hold_bars,
                ))
                return events
            cr = (bar.high - ep) / sd
            cg = (bar.high - ep) / ep if ep > 0 else 0.0
        else:
            if bar.high >= pos.stop_loss:
                pr = max(pos.best_r - self.trail_step, 0.0) if pos.best_r > 0 else -1.0
                exit_cost_r = ep * pos.cost_per_side / sd
                pr -= exit_cost_r
                events.append(self._close_event(
                    bar, EventType.CLOSE_TRAIL if pos.best_r >= self.trail_step else EventType.CLOSE_STOP,
                    pos.stop_loss, pr, hold_bars,
                ))
                return events
            cr = (ep - bar.low) / sd
            cg = (ep - bar.low) / ep if ep > 0 else 0.0

        # 2. Trailing stop 更新 - [8502-Elite] Lock-in Ladder
        if cr > pos.best_r:
            pos.best_r = cr
        if cg > getattr(pos, "best_gain_pct", 0.0):
            pos.best_gain_pct = cg
        current_roi = pos.best_r  # ROI 统一按 R-multiple 定义
        if not gear_enabled:
            if current_roi >= self.stage3_roi:
                new_stage = 3
            elif current_roi >= self.stage2_roi:
                new_stage = 2
            elif current_roi >= self.stage1_roi:
                new_stage = 1
            else:
                new_stage = 0
            pos.stop_stage = max(pos.stop_stage, new_stage)

        if (
            self.drawdown_tp_hwm_gain_pct > 0
            and self.drawdown_tp_min_best_gain_pct > 0
            and float(getattr(pos, "best_gain_pct", 0.0)) >= float(self.drawdown_tp_min_best_gain_pct)
            and (float(getattr(pos, "best_gain_pct", 0.0)) - float(cg)) * 100.0 >= float(self.drawdown_tp_hwm_gain_pct)
            and not getattr(pos, "drawdown_tp_done", False)
        ):
            close_price = bar.close
            pr = current_r - (ep * self.cost_per_side / sd)
            pos.drawdown_tp_done = True
            events.append(self._close_event(
                bar, EventType.CLOSE_DRAWDOWN_TP, close_price, pr, hold_bars,
            ))
            return events

        if (
            self.drawdown_tp_pct > 0
            and self.drawdown_tp_min_hwm_r > 0
            and pos.best_r >= self.drawdown_tp_min_hwm_r
            and current_hwm_drawdown >= self.drawdown_tp_pct
            and not getattr(pos, "drawdown_tp_done", False)
        ):
            close_price = bar.close
            pr = current_r - (ep * self.cost_per_side / sd)
            pos.drawdown_tp_done = True
            events.append(self._close_event(
                bar, EventType.CLOSE_DRAWDOWN_TP, close_price, pr, hold_bars,
            ))
            return events

        if (
            self.principal_out_r > 0
            and self.principal_out_ratio > 0
            and pos.best_r >= self.principal_out_r
            and not getattr(pos, "principal_out_done", False)
        ):
            ratio = max(0.0, min(1.0, float(self.principal_out_ratio)))
            close_price = bar.close
            pr_full = current_r - (ep * self.cost_per_side / sd)
            pos.principal_out_done = True
            events.append(TradeEvent(
                event=EventType.REDUCE_PRINCIPAL_OUT,
                coin=self.coin,
                timestamp=bar.timestamp,
                bar_index=self._bar_idx,
                side=pos.side,
                entry_price=round(pos.entry_price, 8),
                close_price=round(close_price, 8),
                pnl_r=round(pr_full * ratio, 4),
                hold_bars=hold_bars,
                best_r=round(pos.best_r, 4),
                stop_loss=round(pos.stop_loss, 8),
                risk_distance=round(pos.risk_distance, 8),
                close_ratio=ratio,
            ))

            new_tsl = ep
            if pos.side == Side.LONG and new_tsl > pos.stop_loss:
                pos.stop_loss = new_tsl
                pos.last_stop_update_bar = self._bar_idx
                events.append(TradeEvent(
                    event=EventType.TRAIL_UPDATE,
                    coin=self.coin,
                    timestamp=bar.timestamp,
                    bar_index=self._bar_idx,
                    side=pos.side,
                    new_trail_stop=round(new_tsl, 8),
                    best_r=round(pos.best_r, 4),
                ))
            elif pos.side == Side.SHORT and new_tsl < pos.stop_loss:
                pos.stop_loss = new_tsl
                pos.last_stop_update_bar = self._bar_idx
                events.append(TradeEvent(
                    event=EventType.TRAIL_UPDATE,
                    coin=self.coin,
                    timestamp=bar.timestamp,
                    bar_index=self._bar_idx,
                    side=pos.side,
                    new_trail_stop=round(new_tsl, 8),
                    best_r=round(pos.best_r, 4),
                ))
            return events

        if (
            self.principal_out_gain_pct > 0
            and self.principal_out_ratio > 0
            and float(getattr(pos, "best_gain_pct", 0.0)) >= float(self.principal_out_gain_pct)
            and not getattr(pos, "principal_out_done", False)
        ):
            ratio = max(0.0, min(1.0, float(self.principal_out_ratio)))
            close_price = bar.close
            pr_full = current_r - (ep * self.cost_per_side / sd)
            pos.principal_out_done = True
            events.append(TradeEvent(
                event=EventType.REDUCE_PRINCIPAL_OUT,
                coin=self.coin,
                timestamp=bar.timestamp,
                bar_index=self._bar_idx,
                side=pos.side,
                entry_price=round(pos.entry_price, 8),
                close_price=round(close_price, 8),
                pnl_r=round(pr_full * ratio, 4),
                hold_bars=hold_bars,
                best_r=round(pos.best_r, 4),
                stop_loss=round(pos.stop_loss, 8),
                risk_distance=round(pos.risk_distance, 8),
                close_ratio=ratio,
            ))

            new_tsl = ep
            if pos.side == Side.LONG and new_tsl > pos.stop_loss:
                pos.stop_loss = new_tsl
                pos.last_stop_update_bar = self._bar_idx
                events.append(TradeEvent(
                    event=EventType.TRAIL_UPDATE,
                    coin=self.coin,
                    timestamp=bar.timestamp,
                    bar_index=self._bar_idx,
                    side=pos.side,
                    new_trail_stop=round(new_tsl, 8),
                    best_r=round(pos.best_r, 4),
                ))
            elif pos.side == Side.SHORT and new_tsl < pos.stop_loss:
                pos.stop_loss = new_tsl
                pos.last_stop_update_bar = self._bar_idx
                events.append(TradeEvent(
                    event=EventType.TRAIL_UPDATE,
                    coin=self.coin,
                    timestamp=bar.timestamp,
                    bar_index=self._bar_idx,
                    side=pos.side,
                    new_trail_stop=round(new_tsl, 8),
                    best_r=round(pos.best_r, 4),
                ))
            return events

        def _emit_trail_update(new_stop: float, stage_tag: str, detail: str) -> None:
            pos.stop_loss = new_stop
            pos.last_stop_update_bar = self._bar_idx
            events.append(TradeEvent(
                event=EventType.TRAIL_UPDATE,
                coin=self.coin,
                timestamp=bar.timestamp,
                bar_index=self._bar_idx,
                side=pos.side,
                new_trail_stop=round(new_stop, 8),
                best_r=round(pos.best_r, 4),
            ))
            logger.info("[%s] %s %s", stage_tag, self.coin, detail)

        if gear_enabled and pos.last_stop_update_bar != self._bar_idx:
            lev_mult = float(self._effective_leverage() or 0.0)
            if lev_mult <= 0:
                lev_mult = 1.0
            best_gain_pct = float(getattr(pos, "best_gain_pct", 0.0) or 0.0) * 100.0 * lev_mult
            iso = float(getattr(self, "gear_iso_gain_pct", 20.0) or 20.0)
            start_lock = float(getattr(self, "gear_start_lock_gain_pct", 30.0) or 30.0)
            step_lock = float(getattr(self, "gear_step_lock_pct", 10.0) or 10.0)
            step_gain = float(getattr(self, "gear_step_gain_pct", 10.0) or 10.0)
            timeout_hold = int(getattr(self, "gear_timeout_hold_bars", 0) or 0)
            timeout_step_gain = float(getattr(self, "gear_timeout_step_gain_pct", 5.0) or 5.0)
            shrink_per_hour = float(getattr(self, "gear_deadzone_shrink_per_hour_pct", 1.0) or 1.0)
            timeout = bool(timeout_hold > 0 and hold_bars >= timeout_hold)
            initial_sl = float(getattr(pos, "initial_stop_loss", 0.0) or 0.0) or float(pos.stop_loss)
            if timeout and best_gain_pct < iso and shrink_per_hour > 0:
                steps = int((hold_bars - timeout_hold) // 20) if hold_bars >= timeout_hold else 0
                shrink_pct = float(steps) * float(shrink_per_hour)
                if shrink_pct > 0:
                    shrink_price_pct = float(shrink_pct) / float(lev_mult)
                    if pos.side == Side.LONG:
                        desired = min(float(ep), float(initial_sl) + float(ep) * (shrink_price_pct / 100.0))
                        if desired > float(pos.stop_loss) + 1e-12:
                            _emit_trail_update(
                                desired,
                                "GEAR_TIMEOUT_SHRINK",
                                f"held_bars={hold_bars} best_gain={best_gain_pct:.2f}% shrink={shrink_pct:.1f}% old_stop={pos.stop_loss:.4f} new_stop={desired:.4f}",
                            )
                    else:
                        desired = max(float(ep), float(initial_sl) - float(ep) * (shrink_price_pct / 100.0))
                        if desired < float(pos.stop_loss) - 1e-12:
                            _emit_trail_update(
                                desired,
                                "GEAR_TIMEOUT_SHRINK",
                                f"held_bars={hold_bars} best_gain={best_gain_pct:.2f}% shrink={shrink_pct:.1f}% old_stop={pos.stop_loss:.4f} new_stop={desired:.4f}",
                            )

            if best_gain_pct >= start_lock and step_lock > 0:
                lock_pct = 0.0
                if timeout and timeout_step_gain > 0:
                    lock_pct = float(step_lock) + float(int(max(0.0, (best_gain_pct - start_lock)) // float(timeout_step_gain))) * float(step_lock)
                elif step_gain > 0:
                    lock_pct = float(int(max(0.0, (best_gain_pct - iso)) // float(step_gain))) * float(step_lock)
                if lock_pct > 0:
                    lock_price_pct = float(lock_pct) / float(lev_mult)
                    if pos.side == Side.LONG:
                        desired = float(ep) * (1.0 + float(lock_price_pct) / 100.0)
                        if desired > float(pos.stop_loss) + 1e-12:
                            _emit_trail_update(
                                desired,
                                "GEAR_LOCK",
                                f"timeout={int(timeout)} best_gain={best_gain_pct:.2f}% lock={lock_pct:.1f}% old_stop={pos.stop_loss:.4f} new_stop={desired:.4f}",
                            )
                    else:
                        desired = float(ep) * (1.0 - float(lock_price_pct) / 100.0)
                        if desired < float(pos.stop_loss) - 1e-12:
                            _emit_trail_update(
                                desired,
                                "GEAR_LOCK",
                                f"timeout={int(timeout)} best_gain={best_gain_pct:.2f}% lock={lock_pct:.1f}% old_stop={pos.stop_loss:.4f} new_stop={desired:.4f}",
                            )

        elif pos.stop_stage >= 3:
            if pos.stage3_anchor_high <= 0:
                pos.stage3_anchor_high = bar.high
            else:
                pos.stage3_anchor_high = max(pos.stage3_anchor_high, bar.high)
            if pos.stage3_anchor_low <= 0:
                pos.stage3_anchor_low = bar.low
            else:
                pos.stage3_anchor_low = min(pos.stage3_anchor_low, bar.low)

            current_atr = self._tr_buf.mean if self._tr_buf.mean > 0 else (sd / self.atr_sl if self.atr_sl > 0 else 0.0)
            if current_atr > 0 and pos.last_stop_update_bar != self._bar_idx:
                if pos.side == Side.LONG:
                    new_tsl = pos.stage3_anchor_high - 2.5 * current_atr
                    if new_tsl > pos.stop_loss:
                        _emit_trail_update(
                            new_tsl,
                            "8502_STAGE3",
                            f"ROI={current_roi:.2f} anchor_high={pos.stage3_anchor_high:.4f} ATR={current_atr:.4f} old_stop={pos.stop_loss:.4f} new_stop={new_tsl:.4f}",
                        )
                else:
                    new_tsl = pos.stage3_anchor_low + 2.5 * current_atr
                    if new_tsl < pos.stop_loss:
                        _emit_trail_update(
                            new_tsl,
                            "8502_STAGE3",
                            f"ROI={current_roi:.2f} anchor_low={pos.stage3_anchor_low:.4f} ATR={current_atr:.4f} old_stop={pos.stop_loss:.4f} new_stop={new_tsl:.4f}",
                        )

        elif pos.stop_stage >= 2:
            locked_r = current_roi * 0.5
            new_tsl = ep + locked_r * sd if pos.side == Side.LONG else ep - locked_r * sd
            if pos.side == Side.LONG and new_tsl > pos.stop_loss:
                _emit_trail_update(
                    new_tsl,
                    "8502_STAGE2",
                    f"ROI={current_roi:.2f} locked_profit_r={locked_r:.2f} old_stop={pos.stop_loss:.4f} new_stop={new_tsl:.4f}",
                )
            elif pos.side == Side.SHORT and new_tsl < pos.stop_loss:
                _emit_trail_update(
                    new_tsl,
                    "8502_STAGE2",
                    f"ROI={current_roi:.2f} locked_profit_r={locked_r:.2f} old_stop={pos.stop_loss:.4f} new_stop={new_tsl:.4f}",
                )

        elif pos.stop_stage >= 1:
            new_tsl = ep
            if pos.side == Side.LONG and new_tsl > pos.stop_loss:
                _emit_trail_update(
                    new_tsl,
                    "8502_STAGE1",
                    f"ROI={current_roi:.2f} move_to_breakeven old_stop={pos.stop_loss:.4f} new_stop={new_tsl:.4f}",
                )
            elif pos.side == Side.SHORT and new_tsl < pos.stop_loss:
                _emit_trail_update(
                    new_tsl,
                    "8502_STAGE1",
                    f"ROI={current_roi:.2f} move_to_breakeven old_stop={pos.stop_loss:.4f} new_stop={new_tsl:.4f}",
                )

        elif current_roi >= self.trail_step:
            new_tsl = ep + (current_r - self.trail_step) * sd if pos.side == Side.LONG else ep - (current_r - self.trail_step) * sd
            if pos.side == Side.LONG and new_tsl > pos.stop_loss:
                _emit_trail_update(
                    new_tsl,
                    "8502_STAGE0",
                    f"ROI={current_roi:.2f} trail_step={self.trail_step:.2f} old_stop={pos.stop_loss:.4f} new_stop={new_tsl:.4f}",
                )
            elif pos.side == Side.SHORT and new_tsl < pos.stop_loss:
                _emit_trail_update(
                    new_tsl,
                    "8502_STAGE0",
                    f"ROI={current_roi:.2f} trail_step={self.trail_step:.2f} old_stop={pos.stop_loss:.4f} new_stop={new_tsl:.4f}",
                )

        dream_mode_allowed = False
        if not gear_enabled:
            dream_signal_tier = str(getattr(self, "signal_tier", "") or "").upper()
            dream_symbol_bias = self.get_symbol_bias()
            dream_adx = float(self._cur_adx) if not math.isnan(self._cur_adx) else 0.0
            dream_vol_ratio = float(self._cur_vol_ratio) if not math.isnan(self._cur_vol_ratio) else 99.0
            dream_bias_ok = (
                dream_symbol_bias in {"BULLISH", "STRONG_BULLISH"}
                if pos.side == Side.LONG
                else dream_symbol_bias in {"BEARISH", "STRONG_BEARISH"}
            )
            dream_mode_allowed = (
                pos.best_r >= self.max_rr
                and not getattr(pos, '_max_rr_harvested', False)
                and dream_signal_tier in {"S", "A"}
                and dream_bias_ok
                and dream_adx >= 24.0
                and dream_vol_ratio <= max(0.85, self.vol_max + 0.2)
            )

        # [Harvest_V2] MAX_RR 止盈：当ROI达到 max_rr 时，执行80%减仓
        # 剩下20%仓位止损锁定在 max_rr - 1.0R (即回落1个R必平)
        if (not gear_enabled) and pos.best_r >= self.max_rr and not getattr(pos, '_max_rr_harvested', False):
            close_price = bar.close
            # 按实际平仓价计算 PnL (R单位)
            if pos.side == Side.LONG:
                pr = (close_price - ep) / sd
            else:
                pr = (ep - close_price) / sd
            exit_cost_r = ep * pos.cost_per_side / sd
            pr -= exit_cost_r

            if dream_mode_allowed:
                dream_harvest_ratio = 0.35
                dream_lock_r = max(0.5, min(pos.best_r * 0.35, pos.best_r - 0.8))
                if pos.side == Side.LONG:
                    dream_stop_price = ep + dream_lock_r * sd
                else:
                    dream_stop_price = ep - dream_lock_r * sd
                pos.stop_loss = dream_stop_price
                pos.dream_mode_active = True
                pos.dream_mode_trigger_r = pos.best_r
                pos.dream_harvest_ratio = dream_harvest_ratio
                pos._max_rr_harvested = True
                events.append(TradeEvent(
                    event=EventType.CLOSE_MAX_RR,
                    coin=self.coin,
                    timestamp=bar.timestamp,
                    bar_index=self._bar_idx,
                    side=pos.side,
                    entry_price=round(pos.entry_price, 8),
                    close_price=round(close_price, 8),
                    pnl_r=round(pr * dream_harvest_ratio, 4),
                    hold_bars=hold_bars,
                    best_r=round(pos.best_r, 4),
                    stop_loss=round(pos.stop_loss, 8),
                    risk_distance=round(pos.risk_distance, 8),
                    close_ratio=dream_harvest_ratio,
                ))
                logger.warning(
                    "[MOON_MISSION] %s Strong trend confirmed: tier=%s bias=%s adx=%.2f vol_ratio=%.2f harvest=%.0f%% trigger_r=%.2f lock_r=%.2f stop=%.4f",
                    self.coin,
                    dream_signal_tier,
                    dream_symbol_bias,
                    dream_adx,
                    dream_vol_ratio,
                    dream_harvest_ratio * 100.0,
                    pos.best_r,
                    dream_lock_r,
                    dream_stop_price,
                )
                return events

            events.append(TradeEvent(
                event=EventType.CLOSE_MAX_RR,
                coin=self.coin,
                timestamp=bar.timestamp,
                bar_index=self._bar_idx,
                side=pos.side,
                entry_price=round(pos.entry_price, 8),
                close_price=round(close_price, 8),
                pnl_r=round(pr * 0.8, 4),
                hold_bars=hold_bars,
                best_r=round(pos.best_r, 4),
                stop_loss=round(pos.stop_loss, 8),
                risk_distance=round(pos.risk_distance, 8),
                close_ratio=0.8,
            ))
            logger.warning("[Harvest_V2] %s ROI=%.2f >= %.1f, harvested 80%% at %.4f, R=%.4f" % (self.coin, pos.best_r, self.max_rr, close_price, pr))

            # 20%仓位止损锁定在 max_rr - 1.0R
            locked_stop_r = self.max_rr - 1.0
            if pos.side == Side.LONG:
                locked_stop_price = ep + locked_stop_r * sd
            else:
                locked_stop_price = ep - locked_stop_r * sd
            pos.stop_loss = locked_stop_price
            pos._max_rr_harvested = True
            logger.warning("[Harvest_V2] %s 20%% position locked at %.4f (max_rr - 1.0R = %.1fR)" % (self.coin, locked_stop_price, locked_stop_r))

            return events

        if (not gear_enabled) and pos.dream_mode_active and pos.last_stop_update_bar != self._bar_idx:
            current_atr = self._tr_buf.mean if self._tr_buf.mean > 0 else (sd / self.atr_sl if self.atr_sl > 0 else 0.0)
            if current_atr > 0:
                if pos.best_r >= max(self.max_rr + 2.0, pos.dream_mode_trigger_r + 2.0):
                    dream_atr_mult = 1.5
                elif pos.best_r >= max(self.max_rr + 1.0, pos.dream_mode_trigger_r + 1.0):
                    dream_atr_mult = 2.0
                else:
                    dream_atr_mult = 2.8
                if pos.side == Side.LONG:
                    dream_anchor = max(float(bar.close), float(bar.high), float(pos.stage3_anchor_high or bar.high))
                    pos.stage3_anchor_high = dream_anchor
                    dream_stop = dream_anchor - dream_atr_mult * current_atr
                    if dream_stop > pos.stop_loss:
                        _emit_trail_update(
                            dream_stop,
                            "MOON_MISSION",
                            f"dream_mode ATR={current_atr:.4f} mult={dream_atr_mult:.2f} best_r={pos.best_r:.2f} old_stop={pos.stop_loss:.4f} new_stop={dream_stop:.4f}",
                        )
                else:
                    dream_anchor = min(float(bar.close), float(bar.low), float(pos.stage3_anchor_low or bar.low))
                    pos.stage3_anchor_low = dream_anchor
                    dream_stop = dream_anchor + dream_atr_mult * current_atr
                    if dream_stop < pos.stop_loss:
                        _emit_trail_update(
                            dream_stop,
                            "MOON_MISSION",
                            f"dream_mode ATR={current_atr:.4f} mult={dream_atr_mult:.2f} best_r={pos.best_r:.2f} old_stop={pos.stop_loss:.4f} new_stop={dream_stop:.4f}",
                        )

        return events

    def maybe_hermes_stoploss_audit_by_mark(self, *, mark_price: float, now_ts: float | None = None) -> list[TradeEvent]:
        pos = self._position
        if pos is None:
            return []
        if not getattr(pos, "confirmed", True):
            return []
        mp = float(mark_price or 0.0)
        if mp <= 0:
            return []
        if str(os.environ.get("V5_HERMES_STOPLOSS_ENABLE", "0") or "0").strip().lower() not in {"1", "true", "yes", "y", "on"}:
            return []
        if str(getattr(pos, "hermes_audit_pending_id", "") or "").strip():
            return []

        ts0 = float(now_ts) if now_ts is not None else time.time()
        bar_ts_ms = int(ts0 * 1000)

        sd = float(getattr(pos, "risk_distance", 0.0) or 0.0)
        ep = float(getattr(pos, "entry_price", 0.0) or 0.0)
        if sd <= 0 or ep <= 0:
            return []

        if pos.side == Side.LONG:
            pnl_r = (mp - ep) / sd
        else:
            pnl_r = (ep - mp) / sd
        if pnl_r >= 0:
            return []

        lev0 = float(self.live_leverage or 0.0)
        if lev0 <= 0:
            lev0 = float(self._effective_leverage() or 0.0)
        if lev0 <= 0:
            return []

        hold_bars = int(self._bar_idx - int(getattr(pos, "entry_bar", 0) or 0))

        try:
            from engine.hermes_stoploss_audit import maybe_stoploss_audit

            btc_state = BTCDirectionManager.get_instance()
            symbol_bias0 = self.get_symbol_bias()
            step_dec = maybe_stoploss_audit(
                coin=str(self.coin or ""),
                side=str(pos.side.value if hasattr(pos.side, "value") else pos.side),
                pos_id=f"{self.coin}:{int(getattr(pos,'entry_bar',0) or 0)}:{int(getattr(pos,'entry_time',0.0) or 0.0)}",
                entry_price=float(ep),
                mark_price=float(mp),
                stop_loss=float(getattr(pos, "stop_loss", 0.0) or 0.0),
                initial_stop_loss=float(getattr(pos, "initial_stop_loss", 0.0) or (getattr(pos, "stop_loss", 0.0) or 0.0)),
                best_r=float(getattr(pos, "best_r", 0.0) or 0.0),
                best_gain_pct=float(getattr(pos, "best_gain_pct", 0.0) or 0.0),
                hold_bars=int(hold_bars),
                bar_ts_ms=int(bar_ts_ms),
                now_ts=float(ts0),
                leverage=float(lev0),
                last_step_pct=float(getattr(pos, "hermes_audit_last_step_pct", 0.0) or 0.0),
                last_audit_ts=float(getattr(pos, "hermes_audit_last_ts", 0.0) or 0.0),
                policy_llm_enabled=str(os.environ.get("V5_HERMES_STOPLOSS_USE_LLM", "0") or "0").strip().lower() in {"1", "true", "yes", "y", "on"},
                snapshot_extra={
                    "btc_trend_bias": str(BTCDirectionManager.get_trend_bias() or "FLAT"),
                    "btc_price": float(getattr(btc_state, "price", 0.0) or 0.0),
                    "btc_ema_50": float(getattr(btc_state, "ema_50", 0.0) or 0.0),
                    "btc_ema_200": float(getattr(btc_state, "ema_200", 0.0) or 0.0),
                    "btc_omega": float(getattr(btc_state, "omega", 0.0) or 0.0),
                    "btc_vol_ratio": float(getattr(btc_state, "vol_ratio", 0.0) or 0.0),
                    "symbol_bias": str(symbol_bias0 or "FLAT"),
                    "omega": float(self._cur_omega or 0.0),
                    "vol_ratio": float(self._cur_vol_ratio or 0.0),
                    "h_max_4h": float(self._cur_h_max_4h or 0.0),
                    "l_min_4h": float(self._cur_l_min_4h or 0.0),
                },
            )
        except Exception:
            step_dec = None

        if step_dec is None:
            return []

        pos.hermes_audit_last_step_pct = float(step_dec.step_pct)
        pos.hermes_audit_last_ts = float(ts0)
        pos.hermes_audit_last_bar = int(self._bar_idx)
        pos.hermes_last_decision = str(step_dec.decision)
        pos.hermes_last_score = float(step_dec.score)
        pos.hermes_last_reason = str(step_dec.reason or "")
        pos.hermes_last_tighten_pct = float(step_dec.tighten_pct or 0.0)
        pos.hermes_stop_state = "B_ASSESSING"

        bar = Bar(timestamp=str(int(bar_ts_ms)), open=mp, high=mp, low=mp, close=mp, volume=0.0)

        if str(step_dec.decision).upper() == "EXIT":
            close_price = float(mp)
            pr = float(pnl_r) - (ep * float(self.cost_per_side or 0.0) / sd)
            evt = self._close_event(bar, EventType.CLOSE_LOGIC_KILL, close_price, pr, hold_bars)
            evt.instruction_source = "hermes_stoploss"
            evt.audit_id = str(step_dec.audit_id)
            evt.audit_score = float(step_dec.score)
            evt.audit_decision = str(step_dec.decision)
            evt.audit_step_pct = float(step_dec.step_pct)
            evt.audit_reason = str(step_dec.reason or "")
            return [evt]

        if str(step_dec.decision).upper() == "TIGHTEN":
            tp = float(step_dec.tighten_pct or 0.0)
            tp = tp if 0.0 < tp < 0.2 else 0.03
            if pos.side == Side.LONG:
                new_stop = max(float(getattr(pos, "stop_loss", 0.0) or 0.0), float(mp) * (1.0 - tp))
                if new_stop > float(getattr(pos, "stop_loss", 0.0) or 0.0) + 1e-12:
                    pos.stop_loss = new_stop
                    pos.last_stop_update_bar = int(self._bar_idx)
                    pos.hermes_audit_pending_id = str(step_dec.audit_id)
                    return [
                        TradeEvent(
                            event=EventType.TRAIL_UPDATE,
                            coin=self.coin,
                            timestamp=bar.timestamp,
                            bar_index=self._bar_idx,
                            side=pos.side,
                            new_trail_stop=round(new_stop, 8),
                            best_r=round(float(getattr(pos, "best_r", 0.0) or 0.0), 4),
                            instruction_source="hermes_stoploss",
                            audit_id=str(step_dec.audit_id),
                            audit_score=float(step_dec.score),
                            audit_decision=str(step_dec.decision),
                            audit_step_pct=float(step_dec.step_pct),
                            audit_reason=str(step_dec.reason or ""),
                        )
                    ]
            else:
                new_stop = min(float(getattr(pos, "stop_loss", 0.0) or 0.0), float(mp) * (1.0 + tp))
                if new_stop < float(getattr(pos, "stop_loss", 0.0) or 0.0) - 1e-12:
                    pos.stop_loss = new_stop
                    pos.last_stop_update_bar = int(self._bar_idx)
                    pos.hermes_audit_pending_id = str(step_dec.audit_id)
                    return [
                        TradeEvent(
                            event=EventType.TRAIL_UPDATE,
                            coin=self.coin,
                            timestamp=bar.timestamp,
                            bar_index=self._bar_idx,
                            side=pos.side,
                            new_trail_stop=round(new_stop, 8),
                            best_r=round(float(getattr(pos, "best_r", 0.0) or 0.0), 4),
                            instruction_source="hermes_stoploss",
                            audit_id=str(step_dec.audit_id),
                            audit_score=float(step_dec.score),
                            audit_decision=str(step_dec.decision),
                            audit_step_pct=float(step_dec.step_pct),
                            audit_reason=str(step_dec.reason or ""),
                        )
                    ]

        return []

    def maybe_profit_protect_by_mark(self, *, mark_price: float, now_ts: float | None = None) -> list[TradeEvent]:
        pos = self._position
        if pos is None:
            return []
        if not getattr(pos, "confirmed", True):
            return []
        if str(getattr(self, "profit_protect_mode", "") or "").strip().lower() != "gear_lock_profit":
            return []
        if int(getattr(pos, "last_stop_update_bar", -1) or -1) == int(self._bar_idx):
            return []
        mp = float(mark_price or 0.0)
        if mp <= 0:
            return []

        ts0 = float(now_ts) if now_ts is not None else time.time()
        throttle_sec = float(os.environ.get("V5_GEAR_MARK_THROTTLE_SEC", "15") or 15.0)
        last_ts = float(getattr(pos, "gear_last_mark_check_ts", 0.0) or 0.0)
        if ts0 - last_ts < throttle_sec:
            return []
        pos.gear_last_mark_check_ts = ts0

        ep = float(getattr(pos, "entry_price", 0.0) or 0.0)
        if ep <= 0:
            return []
        if pos.side == Side.LONG:
            cg = (mp - ep) / ep
        else:
            cg = (ep - mp) / ep
        if cg > float(getattr(pos, "best_gain_pct", 0.0) or 0.0):
            pos.best_gain_pct = float(cg)

        hold_bars = int(self._bar_idx - int(getattr(pos, "entry_bar", 0) or 0))
        timeout_hold = int(getattr(self, "gear_timeout_hold_bars", 0) or 0)
        timeout = bool(timeout_hold > 0 and hold_bars >= timeout_hold)

        lev_mult = float(self._effective_leverage() or 0.0)
        if lev_mult <= 0:
            lev_mult = 1.0
        best_gain_pct = float(getattr(pos, "best_gain_pct", 0.0) or 0.0) * 100.0 * lev_mult
        iso = float(getattr(self, "gear_iso_gain_pct", 20.0) or 20.0)
        start_lock = float(getattr(self, "gear_start_lock_gain_pct", 30.0) or 30.0)
        step_lock = float(getattr(self, "gear_step_lock_pct", 10.0) or 10.0)
        step_gain = float(getattr(self, "gear_step_gain_pct", 10.0) or 10.0)
        timeout_step_gain = float(getattr(self, "gear_timeout_step_gain_pct", 5.0) or 5.0)
        shrink_per_hour = float(getattr(self, "gear_deadzone_shrink_per_hour_pct", 1.0) or 1.0)
        initial_sl = float(getattr(pos, "initial_stop_loss", 0.0) or 0.0) or float(getattr(pos, "stop_loss", 0.0) or 0.0)

        events: list[TradeEvent] = []
        bar_ts_ms = int(ts0 * 1000)
        bar = Bar(timestamp=str(int(bar_ts_ms)), open=mp, high=mp, low=mp, close=mp, volume=0.0)

        def _emit(new_stop: float) -> None:
            pos.stop_loss = float(new_stop)
            pos.last_stop_update_bar = int(self._bar_idx)
            events.append(
                TradeEvent(
                    event=EventType.TRAIL_UPDATE,
                    coin=self.coin,
                    timestamp=bar.timestamp,
                    bar_index=self._bar_idx,
                    side=pos.side,
                    new_trail_stop=round(float(new_stop), 8),
                    best_r=round(float(getattr(pos, "best_r", 0.0) or 0.0), 4),
                    instruction_source="gear_lock_profit",
                )
            )

        if timeout and best_gain_pct < iso and shrink_per_hour > 0:
            steps = int((hold_bars - timeout_hold) // 20) if hold_bars >= timeout_hold else 0
            shrink_pct = float(steps) * float(shrink_per_hour)
            if shrink_pct > 0:
                shrink_price_pct = float(shrink_pct) / float(lev_mult)
                if pos.side == Side.LONG:
                    desired = min(float(ep), float(initial_sl) + float(ep) * (shrink_price_pct / 100.0))
                    if desired > float(getattr(pos, "stop_loss", 0.0) or 0.0) + 1e-12:
                        _emit(desired)
                else:
                    desired = max(float(ep), float(initial_sl) - float(ep) * (shrink_price_pct / 100.0))
                    if desired < float(getattr(pos, "stop_loss", 0.0) or 0.0) - 1e-12:
                        _emit(desired)

        if best_gain_pct >= start_lock and step_lock > 0:
            lock_pct = 0.0
            if timeout and timeout_step_gain > 0:
                lock_pct = float(step_lock) + float(int(max(0.0, (best_gain_pct - start_lock)) // float(timeout_step_gain))) * float(step_lock)
            elif step_gain > 0:
                lock_pct = float(int(max(0.0, (best_gain_pct - iso)) // float(step_gain))) * float(step_lock)
            if lock_pct > 0:
                lock_price_pct = float(lock_pct) / float(lev_mult)
                if pos.side == Side.LONG:
                    desired = float(ep) * (1.0 + float(lock_price_pct) / 100.0)
                    if desired > float(getattr(pos, "stop_loss", 0.0) or 0.0) + 1e-12:
                        _emit(desired)
                else:
                    desired = float(ep) * (1.0 - float(lock_price_pct) / 100.0)
                    if desired < float(getattr(pos, "stop_loss", 0.0) or 0.0) - 1e-12:
                        _emit(desired)

        return events

    def maybe_hermes_takeprofit_audit_by_mark(self, *, mark_price: float, now_ts: float | None = None) -> list[TradeEvent]:
        pos = self._position
        if pos is None:
            return []
        if not getattr(pos, "confirmed", True):
            return []
        if str(os.environ.get("V5_HERMES_TAKEPROFIT_ENABLE", "0") or "0").strip().lower() not in {"1", "true", "yes", "y", "on"}:
            return []
        if str(getattr(pos, "hermes_tp_audit_pending_id", "") or "").strip():
            return []
        mp = float(mark_price or 0.0)
        if mp <= 0:
            return []
        ts0 = float(now_ts) if now_ts is not None else time.time()
        bar_ts_ms = int(ts0 * 1000)

        ep = float(getattr(pos, "entry_price", 0.0) or 0.0)
        sd = float(getattr(pos, "risk_distance", 0.0) or 0.0)
        if ep <= 0 or sd <= 0:
            return []
        if pos.side == Side.LONG:
            price_gain_pct = (mp - ep) / ep * 100.0
        else:
            price_gain_pct = (ep - mp) / ep * 100.0
        lev0 = float(self._effective_leverage() or 0.0)
        if lev0 <= 0:
            lev0 = 1.0
        current_roi_pct = price_gain_pct * lev0
        if current_roi_pct <= 0:
            return []

        best_gain_price_frac = float(getattr(pos, "best_gain_pct", 0.0) or 0.0)
        best_roi_pct = best_gain_price_frac * 100.0 * lev0
        if current_roi_pct > best_roi_pct:
            best_roi_pct = current_roi_pct
            pos.best_gain_pct = float(current_roi_pct / 100.0 / lev0)
        if best_roi_pct < float(os.environ.get("V5_HERMES_TP_MIN_BEST_ROI_PCT", "20") or 20.0):
            return []

        drawdown_pct = max(0.0, float(best_roi_pct) - float(current_roi_pct))
        dd_step_size = float(os.environ.get("V5_HERMES_TP_DD_STEP_PCT", "5") or 5.0)
        dd_step_size = dd_step_size if dd_step_size > 0 else 5.0
        dd_step = float(int(drawdown_pct // dd_step_size) * dd_step_size)
        if dd_step <= 0.0:
            return []
        last_step = float(getattr(pos, "hermes_tp_audit_last_step_pct", 0.0) or 0.0)
        if dd_step <= last_step + 1e-9:
            return []
        pos.hermes_tp_audit_last_step_pct = dd_step
        pos.hermes_tp_audit_last_ts = ts0
        pos.hermes_tp_audit_last_bar = int(self._bar_idx)

        hold_bars = int(self._bar_idx - int(getattr(pos, "entry_bar", 0) or 0))
        try:
            from engine.hermes_takeprofit_audit import maybe_takeprofit_audit

            btc_state = BTCDirectionManager.get_instance()
            symbol_bias0 = self.get_symbol_bias()
            dec = maybe_takeprofit_audit(
                coin=str(self.coin or ""),
                side=str(pos.side.value if hasattr(pos.side, "value") else pos.side),
                pos_id=f"{self.coin}:{int(getattr(pos,'entry_bar',0) or 0)}:{int(getattr(pos,'entry_time',0.0) or 0.0)}",
                best_roi_pct=float(best_roi_pct),
                current_roi_pct=float(current_roi_pct),
                drawdown_step_pct=float(dd_step),
                drawdown_pct=float(drawdown_pct),
                hold_bars=int(hold_bars),
                bar_ts_ms=int(bar_ts_ms),
                now_ts=float(ts0),
                policy_llm_enabled=str(os.environ.get("V5_HERMES_TAKEPROFIT_USE_LLM", "0") or "0").strip().lower() in {"1", "true", "yes", "y", "on"},
                snapshot_extra={
                    "btc_trend_bias": str(BTCDirectionManager.get_trend_bias() or "FLAT"),
                    "btc_price": float(getattr(btc_state, "price", 0.0) or 0.0),
                    "btc_ema_50": float(getattr(btc_state, "ema_50", 0.0) or 0.0),
                    "btc_ema_200": float(getattr(btc_state, "ema_200", 0.0) or 0.0),
                    "btc_omega": float(getattr(btc_state, "omega", 0.0) or 0.0),
                    "btc_vol_ratio": float(getattr(btc_state, "vol_ratio", 0.0) or 0.0),
                    "symbol_bias": str(symbol_bias0 or "FLAT"),
                    "omega": float(self._cur_omega or 0.0),
                    "vol_ratio": float(self._cur_vol_ratio or 0.0),
                    "h_max_4h": float(self._cur_h_max_4h or 0.0),
                    "l_min_4h": float(self._cur_l_min_4h or 0.0),
                },
            )
        except Exception:
            dec = None

        if dec is None:
            return []

        pos.hermes_tp_last_decision = str(dec.decision)
        pos.hermes_tp_last_score = float(dec.score)
        pos.hermes_tp_last_reason = str(dec.reason or "")

        bar = Bar(timestamp=str(int(bar_ts_ms)), open=mp, high=mp, low=mp, close=mp, volume=0.0)
        if str(dec.decision).upper() == "EXIT":
            pos.hermes_tp_audit_pending_id = str(dec.audit_id)
            pnl_r = (mp - ep) / sd if pos.side == Side.LONG else (ep - mp) / sd
            pr = float(pnl_r) - (ep * float(self.cost_per_side or 0.0) / sd)
            evt = self._close_event(bar, EventType.CLOSE_LOGIC_KILL, float(mp), float(pr), hold_bars)
            evt.instruction_source = "hermes_takeprofit"
            evt.audit_id = str(dec.audit_id)
            evt.audit_score = float(dec.score)
            evt.audit_decision = str(dec.decision)
            evt.audit_step_pct = float(dec.step_pct)
            evt.audit_reason = str(dec.reason or "")
            return [evt]
        return []

    def _close_event(
        self, bar: Bar, event_type: EventType,
        close_price: float, pnl_r: float, hold_bars: int,
    ) -> TradeEvent:
        """创建平仓事件并清理持仓"""
        pos = self._position
        evt = TradeEvent(
            event=event_type,
            coin=self.coin,
            timestamp=bar.timestamp,
            bar_index=self._bar_idx,
            side=pos.side,
            entry_price=round(pos.entry_price, 8),
            close_price=round(close_price, 8),
            pnl_r=round(pnl_r, 4),
            hold_bars=hold_bars,
            best_r=round(pos.best_r, 4),
            stop_loss=round(pos.stop_loss, 8),
            risk_distance=round(pos.risk_distance, 8),
        )
        self._last_exit_bar = self._bar_idx
        # V5 Live Stable: 通知保险丝层本笔条目收尾 (平仓)
        try:
            DirectionFuse.finalize(self.coin, reason=str(event_type.value if hasattr(event_type, "value") else event_type))
        except Exception as _e:
            logger.warning(f"[FUSE] finalize on close failed for {self.coin}: {_e}")
        self._position = None
        return evt

    def confirm_hermes_stop_applied(self, audit_id: str) -> None:
        pos = self._position
        if not pos:
            return
        aid = str(audit_id or "").strip()
        if not aid:
            return
        if str(getattr(pos, "hermes_audit_pending_id", "") or "") != aid:
            return
        pos.hermes_audit_pending_id = ""
        pos.hermes_stop_state = "C_TIGHTENED"
        pos.hermes_last_apply_failed_bar = -999999

    def mark_hermes_stop_apply_failed(self, audit_id: str) -> None:
        pos = self._position
        if not pos:
            return
        aid = str(audit_id or "").strip()
        if not aid:
            return
        if str(getattr(pos, "hermes_audit_pending_id", "") or "") != aid:
            return
        pos.hermes_last_apply_failed_bar = int(self._bar_idx)

    def confirm_hermes_tp_applied(self, audit_id: str) -> None:
        pos = self._position
        if not pos:
            return
        aid = str(audit_id or "").strip()
        if not aid:
            return
        if str(getattr(pos, "hermes_tp_audit_pending_id", "") or "") != aid:
            return
        pos.hermes_tp_audit_pending_id = ""
        pos.hermes_tp_last_apply_failed_bar = -999999

    def mark_hermes_tp_apply_failed(self, audit_id: str) -> None:
        pos = self._position
        if not pos:
            return
        aid = str(audit_id or "").strip()
        if not aid:
            return
        if str(getattr(pos, "hermes_tp_audit_pending_id", "") or "") != aid:
            return
        pos.hermes_tp_last_apply_failed_bar = int(self._bar_idx)

    # ─────────────────────────────────────────
    # 状态查询
    # ─────────────────────────────────────────

    @property
    def has_position(self) -> bool:
        return self._position is not None

    @property
    def position_side(self) -> Optional[Side]:
        return self._position.side if self._position else None

    @property
    def bar_count(self) -> int:
        return self._bar_idx + 1

    def get_state(self) -> dict:
        """返回当前状态快照 (可序列化)"""
        pos_dict = None
        if self._position:
            p = self._position
            
            # 计算当前R值和保证金亏损比例
            current_r = 0.0
            if p.side == Side.LONG:
                current_r = (self._cur_price - p.entry_price) / p.risk_distance if p.risk_distance > 0 else 0.0
            else:
                current_r = (p.entry_price - self._cur_price) / p.risk_distance if p.risk_distance > 0 else 0.0
            
            margin_loss_distance = self.get_margin_loss_distance(p.entry_price)
            current_price_move = abs(self._cur_price - p.entry_price)
            margin_loss_pct = (current_price_move / margin_loss_distance * 100) if margin_loss_distance > 0 else 0

            current_gain_pct = 0.0
            if float(p.entry_price or 0.0) > 0:
                if p.side == Side.LONG:
                    current_gain_pct = (float(self._cur_price) - float(p.entry_price)) / float(p.entry_price) * 100.0
                else:
                    current_gain_pct = (float(p.entry_price) - float(self._cur_price)) / float(p.entry_price) * 100.0
            best_gain_pct = float(getattr(p, "best_gain_pct", 0.0) or 0.0) * 100.0
            
            # 距离回撤熔断线的R值
            drawdown_distance_r = p.best_r - current_r if p.best_r >= 1.0 else 0.0
            
            pos_dict = {
                "side": p.side.value,
                "entry_bar": p.entry_bar,
                "entry_price": round(p.entry_price, 8),
                "entry_time": p.entry_time,
                "stop_loss": round(p.stop_loss, 8),
                "risk_distance": round(p.risk_distance, 8),
                "best_r": round(p.best_r, 4),
                "hold_bars": self._bar_idx - p.entry_bar,
                # Zero-Liquidation 数据
                "margin_loss_pct": round(margin_loss_pct, 1),
                "margin_loss_r": round((margin_loss_distance / p.risk_distance) if p.risk_distance > 0 else 0.0, 4),
                "actual_leverage": int(self._effective_leverage()),
                "price_risk_cap_pct": round(float(self.max_price_risk) * 100, 4),
                "margin_loss_cap_pct": round(self.get_current_max_loss_pct() * 100, 4),
                "current_r": round(current_r, 4),
                "current_gain_pct": round(current_gain_pct, 2),
                "best_gain_pct": round(best_gain_pct, 2),
                "drawdown_distance_r": round(drawdown_distance_r, 4),
                "hermes_stop_state": str(getattr(p, "hermes_stop_state", "") or ""),
                "hermes_audit_pending_id": str(getattr(p, "hermes_audit_pending_id", "") or ""),
                "hermes_audit_last_step_pct": float(getattr(p, "hermes_audit_last_step_pct", 0.0) or 0.0),
                "hermes_last_decision": str(getattr(p, "hermes_last_decision", "") or ""),
                "hermes_last_score": float(getattr(p, "hermes_last_score", 0.0) or 0.0),
                "hermes_last_reason": str(getattr(p, "hermes_last_reason", "") or ""),
                "hermes_tp_audit_pending_id": str(getattr(p, "hermes_tp_audit_pending_id", "") or ""),
                "hermes_tp_audit_last_step_pct": float(getattr(p, "hermes_tp_audit_last_step_pct", 0.0) or 0.0),
                "hermes_tp_last_decision": str(getattr(p, "hermes_tp_last_decision", "") or ""),
                "hermes_tp_last_score": float(getattr(p, "hermes_tp_last_score", 0.0) or 0.0),
                "hermes_tp_last_reason": str(getattr(p, "hermes_tp_last_reason", "") or ""),
                # GHOST_GUARD 防御模式状态
                "divergence_detected": p.divergence_detected,
                "divergence_bars_count": p.divergence_bars_count,
                "tight_trail_mode": p.tight_trail_mode,
            }
        return {
            "coin": self.coin,
            "bar_index": self._bar_idx,
            "position": pos_dict,
            "last_exit_bar": self._last_exit_bar,
            "last_open_block_reason": self._last_open_block_reason,
            "indicators": {
                "omega": round(self._cur_omega, 4) if not math.isnan(self._cur_omega) else None,
                "vol_ratio": round(self._cur_vol_ratio, 4) if not math.isnan(self._cur_vol_ratio) else None,
                "turnover_3m": round(self._cur_turnover_3m, 6) if self._cur_turnover_3m > 0 else None,
                "turnover_ratio_20": round(self._cur_turnover_ratio_20, 4) if not math.isnan(self._cur_turnover_ratio_20) else None,
                "turnover_surge_consec": int(self._turnover_surge_consec),
                "disp_abs": round(self._cur_disp_abs, 8) if self._cur_disp_abs > 0 else None,
                "efficiency": round(self._cur_efficiency, 12) if not math.isnan(self._cur_efficiency) else None,
                "v_ratio": round(self._cur_v_ratio, 4) if not math.isnan(self._cur_v_ratio) else None,
                "k_ratio": round(self._cur_k_ratio, 4) if not math.isnan(self._cur_k_ratio) else None,
                "e_ratio": round(self._cur_e_ratio, 4) if not math.isnan(self._cur_e_ratio) else None,
                "vpe_decision": self._last_vpe_decision,
                "kappa_mom5": round(self._cur_kappa_mom5, 6),
                "atr": round(self._cur_atr, 8) if not math.isnan(self._cur_atr) else None,
                "ema50": round(self._ema_50, 8) if self._ema_50 > 0 else None,
                "ema200": round(self._ema_200, 8) if self._ema_200 > 0 else None,
                "ema200_slope_pct": round(self._ema200_slope_pct, 6),
                "symbol_bias": self.get_symbol_bias(),
                "shadow_dc_v1": self._shadow_dc_ctx,
                "shadow_dc_v1_diag": self._shadow_dc_diag,
            },
            "max_margin_loss_ratio": self.max_margin_loss_ratio,
        }

    def force_flatten(self) -> None:
        """强制平仓"""
        if self._position is not None:
            self._force_flatten_pending = True
            self._last_flatten_ts = time.time()  # 记录平仓时间
        self._position = None
        self._last_exit_bar = self._bar_idx

    def abort_open(self) -> None:
        pos = self._position
        if pos is None:
            return
        if getattr(pos, "confirmed", True):
            return
        self._position = None

    def confirm_open_filled(self, *, entry_time: float, quantity: float) -> None:
        pos = self._position
        if pos is None:
            return
        pos.position_qty = float(quantity or 0.0)
        pos.entry_time = float(entry_time or pos.entry_time or 0.0)
        pos.confirmed = True
        # V5 Live Stable: 开仓确认后登记保险丝条目
        try:
            side_str = "LONG" if pos.side == Side.LONG else "SHORT"
            DirectionFuse.register_entry(
                symbol=self.coin,
                side=side_str,
                entry_price=float(pos.entry_price),
                risk_distance=float(pos.risk_distance),
                entry_bar=int(pos.entry_bar),
                entry_ts=float(pos.entry_time or time.time()),
            )
        except Exception as _e:
            logger.warning(f"[FUSE] register_entry failed for {self.coin}: {_e}")

    def confirm_flatten_complete(self) -> None:
        """确认平仓完成，用于解除防双向开单锁定"""
        self._force_flatten_pending = False
