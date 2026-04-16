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
import time
from collections import deque
from dataclasses import dataclass, field, asdict
from enum import Enum
from pathlib import Path
from typing import Optional

# Alpha Override imports
from engine.alpha_override import check_alpha_override, BTCDirectionManager

# 配置诊断日志
DIAGNOSTICS_LOG_PATH = Path("./shared/vault/stargold/diagnostics.log")
DIAGNOSTICS_LOG_PATH.parent.mkdir(parents=True, exist_ok=True)

# 配置日志记录器
logger = logging.getLogger("diagnostics")
logger.setLevel(logging.INFO)
handler = logging.FileHandler(DIAGNOSTICS_LOG_PATH)
handler.setLevel(logging.INFO)
formatter = logging.Formatter('%(asctime)s - %(message)s')
handler.setFormatter(formatter)
logger.addHandler(handler)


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
    REDUCE_BTC_REVERSAL = "REDUCE_BTC_REVERSAL"
    CLOSE_BTC_REVERSAL = "CLOSE_BTC_REVERSAL"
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
class TradeEvent:
    """交易事件 — 前端可直接执行的指令"""
    event: EventType
    coin: str
    timestamp: str        # 触发时间 (K 线 timestamp)
    bar_index: int        # 当前 K 线序号

    # 开仓字段
    side: Optional[Side] = None
    entry_price: float = 0.0       # 建议入场价 (含滑点)
    entry_price_raw: float = 0.0   # 原始入场价 (不含成本)
    stop_loss: float = 0.0         # 初始止损价
    risk_distance: float = 0.0     # 止损距离 (ATR × atr_sl)
    atr_value: float = 0.0         # 当前 ATR 值
    position_risk_pct: float = 0.0 # 仓位风险比例 (5%)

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

    # Zero-Liquidation 预挂止损价格 (80%保证金亏损线)
    zero_liquidation_sl: float = 0.0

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
    best_r: float = 0.0        # 最大有利偏移
    position_qty: float = 0.0
    cost_per_side: float = 0.0
    entry_time: float = 0.0     # 开仓时间戳
    
    # 背离检测状态 (GHOST_GUARD 防御模式)
    divergence_detected: bool = False       # 是否检测到背离
    divergence_bars_count: int = 0          # 背离持续 K 线数
    tight_trail_mode: bool = False          # 是否启用紧凑追踪 (0.1R)
    tight_trail_step: float = 0.1           # 紧凑追踪步长 (0.1R)
    guard_activation_bar: int = -1          # 激活防御模式的 K 线序号
    btc_reversal_reduced: bool = False
    _max_rr_harvested: bool = False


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
        # κ/Ω 窗口
        kappa_window: int = 480,
    ) -> None:
        self.coin = coin

        # 信号层参数
        self.omega_low = omega_low
        self.omega_high = omega_high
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
        
        # Zero-Liquidation 防爆仓参数
        self.max_margin_loss_ratio = 0.8  # 80%保证金亏损强制平仓线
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

        # 滚动缓冲区
        self._amp_buf = RollingBuffer(kappa_window)     # Σ|close-open|
        self._vol_buf = RollingBuffer(kappa_window)     # Σvolume
        self._entity_buf = RollingBuffer(kappa_window)  # 24H 实体均值
        self._vol_mean_buf = RollingBuffer(kappa_window) # 24H 成交量均值
        self._h_4h_buf = RollingBuffer(80)   # 4H high (shift(1))
        self._l_4h_buf = RollingBuffer(80)   # 4H low (shift(1))
        self._kappa_hist: deque[float] = deque(maxlen=5) # κ 短期历史 (5根)

        # ATR
        self._tr_buf = RollingBuffer(atr_period)
        self._prev_close: Optional[float] = None

        # 状态
        self._bar_idx: int = -1
        self._position: Optional[OpenPosition] = None
        self._last_exit_bar: int = -999999
        self._pending_signal_bar: int = -1
        self._pending_signal_side: Optional[Side] = None
        self._force_flatten_pending: bool = False  # 防双向开单标志
        self._last_flatten_ts: float = 0.0  # 上次平仓时间戳
        self._desync_fix_count: dict = {}  # 防重复强平计数

        # 当前根指标 (用于诊断输出)
        self._cur_omega: float = 0.0
        self._cur_vol_ratio: float = 0.0
        self._cur_kappa_mom5: float = 0.0
        self._cur_atr: float = float("nan")
        self._cur_price: float = 0.0  # 当前价格，用于状态显示
        
        # EMA 趋势指标 (用于Alpha Override趋势偏见)
        self._ema_200: float = 0.0  # 200周期EMA
        self._ema_50: float = 0.0   # 50周期EMA
        self._ema_period_200: int = 200
        self._ema_period_50: int = 50
        self._ema_init_complete: bool = False  # EMA初始化完成标志
        self._ema_price_buf: list = []  # EMA初始化用价格缓冲区

        # 诊断限频 (避免刷屏)
        self._last_omega_nan_log_ts: float = 0.0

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

        return cls(
            coin=coin,
            omega_low=sig["omega_range"][0],
            omega_high=sig["omega_range"][1],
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
        5. 止盈: 达到最大R:R或追踪止损触发时止盈
        6. 止损: 触及ATR止损或超时平仓
        """
        self._bar_idx += 1
        self._cur_price = bar.close  # 更新当前价格
        events: list[TradeEvent] = []

        # 0. 更新EMA趋势指标
        self._update_ema(bar.close)

        # 1. 更新指标 (信号生成的基础)
        self._update_indicators(bar)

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
                self._ema_init_complete = True
                self._ema_price_buf.clear()  # 清空缓冲区节省内存
        else:
            # EMA 递推计算
            alpha_200 = 2 / (self._ema_period_200 + 1)
            alpha_50 = 2 / (self._ema_period_50 + 1)
            
            self._ema_200 = alpha_200 * price + (1 - alpha_200) * self._ema_200
            self._ema_50 = alpha_50 * price + (1 - alpha_50) * self._ema_50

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
        self._prev_close = bar.close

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

        # RVR 事件: entity > 3x 24H均值
        is_event = False
        if self._entity_buf.ready and self._entity_buf.mean > 0:
            is_event = amp > self._entity_buf.mean * 3.0

        # 保存当前值
        self._cur_omega = omega
        self._cur_vol_ratio = vol_ratio
        self._cur_kappa_mom5 = kappa_mom5
        self._cur_h_max_4h = h_max_4h
        self._cur_l_min_4h = l_min_4h
        self._cur_is_event = is_event
        self._cur_atr = self._tr_buf.mean if self._tr_buf.ready else float("nan")
        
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

        # 冷却期检查
        if self._bar_idx <= self._last_exit_bar + self.cooldown:
            reason = f"Cooldown_Period_Active ({self._bar_idx} <= {self._last_exit_bar + self.cooldown})"
            logger.info(f"[{self.coin}_V5: ENTRY_REJECTED | Reason: {reason}")
            return None

        # RVR 事件排除
        if self._cur_is_event:
            reason = "RVR_Event_Detected"
            logger.info(f"[{self.coin}_V5: ENTRY_REJECTED | Reason: {reason}")
            return None

        # Ω 区间过滤
        om = self._cur_omega
        if math.isnan(om) or om <= self.omega_low:
            reason = f"Omega_Below_Threshold ({om:.2f} <= {self.omega_low})"
            logger.info(f"[{self.coin}_V5: ENTRY_REJECTED | Reason: {reason}")
            return None
        if self.omega_high < 900.0 and om >= self.omega_high:
            reason = f"Omega_Above_Threshold ({om:.2f} >= {self.omega_high})"
            logger.info(f"[{self.coin}_V5: ENTRY_REJECTED | Reason: {reason}")
            return None

        # 缩量过滤
        vr = self._cur_vol_ratio
        if math.isnan(vr) or vr >= self.vol_max:
            reason = f"Volume_Ratio_Too_High ({vr:.2f} >= {self.vol_max})"
            logger.info(f"[{self.coin}_V5: ENTRY_REJECTED | Reason: {reason}")
            return None

        # 4H 极值有效性
        hm = self._cur_h_max_4h
        lm = self._cur_l_min_4h
        if math.isnan(hm) or math.isnan(lm) or hm <= 0 or lm <= 0:
            reason = "4H_Extrema_Not_Ready"
            logger.info(f"[{self.coin}_V5: ENTRY_REJECTED | Reason: {reason}")
            return None

        # 4H 边缘触发
        c = bar.close
        alert_high = c >= hm * (1.0 - self.edge_thr)  # 触碰上轨 → short
        alert_low = c <= lm * (1.0 + self.edge_thr)   # 触碰下轨 → long

        if alert_high:
            if self.use_kappa_filter:
                km = self._cur_kappa_mom5
                if not math.isnan(km) and km > 0:
                    reason = f"Kappa_Filter_Rejected (kappa_mom5={km:.6f} > 0)"
                    logger.info(f"[{self.coin}_V5: ENTRY_REJECTED | Reason: {reason}")
                    return None
            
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
                    logger.info(f"[{self.coin}_V5: ENTRY_REJECTED | Reason: {reason}")
                    return None
                
                # Signal adjusted but still valid - log the adjustment
                self._alpha_override_adjusted = override_result
            
            return Side.SHORT
        
        elif alert_low:
            if self.use_kappa_filter:
                km = self._cur_kappa_mom5
                if not math.isnan(km) and km < 0:
                    reason = f"Kappa_Filter_Rejected (kappa_mom5={km:.6f} < 0)"
                    logger.info(f"[{self.coin}_V5: ENTRY_REJECTED | Reason: {reason}")
                    return None
            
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
                    logger.info(f"[{self.coin}_V5: ENTRY_REJECTED | Reason: {reason}")
                    return None
                
                # Signal adjusted but still valid - log the adjustment
                self._alpha_override_adjusted = override_result
            
            return Side.LONG

        # 没有触碰边缘
        reason = "No_Edge_Trigger"
        logger.info(f"[{self.coin}_V5: ENTRY_REJECTED | Reason: {reason}")
        return None

    # ─────────────────────────────────────────
    # 开仓 (与回测 bt_v4 入场逻辑一致)
    # ─────────────────────────────────────────

    def _try_open(self, bar: Bar, side: Optional[Side] = None) -> Optional[TradeEvent]:
        """尝试开仓"""
        if self._position is not None:
            return None

        time_since_flatten = time.time() - self._last_flatten_ts
        if self._force_flatten_pending or time_since_flatten < 10.0:
            if self._force_flatten_pending:
                logger.warning(f"[{self.coin}] Blocked: force_flatten pending")
            else:
                remaining = int(10.0 - time_since_flatten)
                logger.warning(f"[{self.coin}] Blocked: %ds cooldown since last flatten", remaining)
            return None

        if side is None:
            side = self._pending_signal_side
        if side is None:
            return None

        atr = self._cur_atr
        if math.isnan(atr):
            return None

        ep_raw = bar.open  # 入场价取开盘价 (与回测一致)
        sd = atr * self.atr_sl
        if sd < 1e-12 or ep_raw < 1e-12:
            return None

        # 冷却期检查
        if self._bar_idx <= self._last_exit_bar + self.cooldown:
            return None

        # Entry cost
        if side == Side.LONG:
            ep = ep_raw * (1.0 + self.cost_per_side)
            sl = ep - sd
        else:
            ep = ep_raw * (1.0 - self.cost_per_side)
            sl = ep + sd
        
        # ─────────────────────────────────────────
        # Zero-Liquidation 止损线前置校准
        # 如果逻辑止损超过80%保证金亏损线，回缩到80%损位
        # ─────────────────────────────────────────
        margin_loss_atr_ratio = self.max_margin_loss_ratio / self.risk_pct if self.risk_pct > 0 else 999
        max_loss_atr = margin_loss_atr_ratio * self.atr_sl  # 对应的ATR倍数
        
        # 计算 Zero-Liquidation 止损价格 (80%保证金亏损线)
        if side == Side.LONG:
            zero_liq_sl = ep - max_loss_atr * atr  # LONG: 下跌到此处触发
            if sl < zero_liq_sl:  # 逻辑止损太远，回缩到80%损位
                sl = zero_liq_sl
                logger.info(f"[ZERO_LIQUIDATION_CALIBRATED] {self.coin} LONG: SL calibrated to 80% margin line at {sl:.4f}")
        else:
            zero_liq_sl = ep + max_loss_atr * atr  # SHORT: 上涨到此处触发
            if sl > zero_liq_sl:  # 逻辑止损太远，回缩到80%损位
                sl = zero_liq_sl
                logger.info(f"[ZERO_LIQUIDATION_CALIBRATED] {self.coin} SHORT: SL calibrated to 80% margin line at {sl:.4f}")

        # 保存 Zero-Liquidation 止损价供交易所预挂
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
            risk_distance=sd,
            best_r=0.0,
            cost_per_side=self.cost_per_side,
            entry_time=bar.timestamp,
        )

        return TradeEvent(
            event=EventType.OPEN_LONG if side == Side.LONG else EventType.OPEN_SHORT,
            coin=self.coin,
            timestamp=bar.timestamp,
            bar_index=self._bar_idx,
            side=side,
            entry_price=round(ep, 8),
            entry_price_raw=round(ep_raw, 8),
            stop_loss=round(sl, 8),
            risk_distance=round(sd, 8),
            atr_value=round(atr, 8),
            position_risk_pct=override_risk,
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

        events: list[TradeEvent] = []
        sd = pos.risk_distance
        ep = pos.entry_price
        hold_bars = self._bar_idx - pos.entry_bar
        
        # ─────────────────────────────────────────
        # Zero-Liquidation: 每秒检查保证金亏损
        # 如果保证金亏损达到80%，立即市价平仓
        # ─────────────────────────────────────────
        import time
        now_ts = time.time()
        if now_ts - self._last_liquidation_check_ts >= 1.0:  # 每秒检查
            self._last_liquidation_check_ts = now_ts
            
            # 计算当前浮动盈亏 (R-multiple)
            if pos.side == Side.LONG:
                pnl_r = (bar.close - ep) / sd
            else:
                pnl_r = (ep - bar.close) / sd
            
            # 保证金亏损比例 = 亏损R * 风险比例
            # 当亏损达到 0.8 / risk_pct 时，保证金亏损80%
            margin_loss_threshold = self.max_margin_loss_ratio / self.risk_pct if self.risk_pct > 0 else 999
            
            if pnl_r <= -margin_loss_threshold:
                # 触发强制平仓 - 不看任何指标
                close_price = bar.close
                pr = pnl_r - (ep * self.cost_per_side / sd)  # 扣除成本
                
                logger.warning(f"[ZERO_LIQUIDATION] {self.coin} margin loss >= 80%, FORCE CLOSE at {close_price:.4f}, PnL_R={pnl_r:.4f}")
                
                events.append(self._close_event(
                    bar, EventType.CLOSE_STOP, close_price, pr, hold_bars,
                ))
                return events
        
        # ─────────────────────────────────────────
        # 超时平仓: 持仓超过 max_hold_bars 根K线，市价平仓
        # ─────────────────────────────────────────
        if self.max_hold_bars > 0 and hold_bars >= self.max_hold_bars:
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
                # 规则 3: 强者恒强豁免 - Omega > 1.5 维持原有大波段
                if current_omega >= 1.5:
                    logger.info(f"[GHOST_GUARD] {self.coin} OMEGA_EXEMPT: omega={current_omega:.2f} >= 1.5, keeping original logic")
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
# [8502-Elite V6] 多维度反转平仓 (Smart_Reverse_Exit)
# BTC 信号与持仓方向相反时，根据 ROI 分类处理
        # 趋势偏见过滤器增强: 同时考虑BTC持仓方向和EMA趋势偏见
        # ───────────────────────────────────────────────────────────────────────
        
        # 获取BTC趋势偏见
        trend_bias = BTCDirectionManager.get_trend_bias()
        btc_ema = BTCDirectionManager.get_instance().ema_200
        btc_omega = BTCDirectionManager.get_instance().omega
        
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
        
        if btc_direction in {"LONG", "SHORT"} or trend_bias != "FLAT":
            
            if btc_reversal and not pos.btc_reversal_reduced:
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
                    pr = current_r - (ep * pos.cost_per_side / sd) if sd > 0 else current_r
                    logger.warning(f"[8502_V6] {self.coin} BTC reversal + ROI={current_r:.2f}<=0%, FULL CLOSE (Market)")
                    events.append(self._close_event(bar, EventType.CLOSE_BTC_REVERSAL, close_price, pr, hold_bars))
                    return events
                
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

        # 2. Trailing stop 更新 - [8502-Elite] Lock-in Ladder
        if cr > pos.best_r:
            pos.best_r = cr
        
        # 计算当前 ROI (基于 risk_distance)
        current_roi = pos.best_r  # 已经是以 risk_distance 为单位的倍数
        
        # 计算 ATR 自适应回撤比例
        current_atr = self._tr_buf.mean
        if current_atr > 0 and self._atr_24h_mean > 0:
            relative_atr = current_atr / self._atr_24h_mean
        else:
            relative_atr = 1.0
        
        # 根据波动率确定回撤容忍度
        if relative_atr > self.volatility_high_threshold:
            # 高波动：回撤容忍度 35%
            drawdown_pct = 0.35
        elif relative_atr < self.volatility_low_threshold:
            # 低波动/阴跌：回撤容忍度 15%
            drawdown_pct = 0.15
        else:
            # 正常波动：回撤容忍度 30%
            drawdown_pct = 0.30
        
        # [Harvest_V2] 高位追踪加速：当ROI >= 300% 时，收紧回撤容忍度至10%
        if current_roi >= 3.0:
            drawdown_pct = 0.10
            logger.info("[Harvest_V2] %s ROI=%.2f >= 300%%, tightened drawdown to 10%%" % (self.coin, current_roi))
        
        # ───────────────────────────────────────────────────────────────────────
        # Stage 3: ROI ≥ 200% → 启动动态追踪止损 (ATR 自适应) [最高优先级]
        # ───────────────────────────────────────────────────────────────────────
        if current_roi >= self.stage3_roi:
            # 动态追踪：从最高点回撤 drawdown_pct 时触发
            hwm_r = pos.best_r
            trigger_r = hwm_r * (1 - drawdown_pct)
            
            current_r = cr
            
            # 检查是否触发回撤止损
            if current_r <= trigger_r and hwm_r >= self.stage3_roi:
                pr = current_r - (ep * self.cost_per_side / sd)
                close_price = bar.close
                events.append(self._close_event(
                    bar, EventType.CLOSE_TRAIL, close_price, pr, hold_bars,
                ))
                logger.warning(f"[8502_STAGE3_DRAWDOWN] {self.coin} ROI={current_r:.2f} triggered drawdown {drawdown_pct*100:.0f}%, closing at {close_price:.4f}, R={pr:.4f}")
                return events
            
            # 继续更新追踪止损
            new_tsl = ep + (current_r - self.trail_step) * sd if pos.side == Side.LONG else ep - (current_r - self.trail_step) * sd
            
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
                logger.info(f"[8502_STAGE3] {self.coin} ROI={current_roi:.2f}, ATR={relative_atr:.2f}, drawdown_tolerance={drawdown_pct*100:.0f}%, stop={new_tsl:.4f}")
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
                logger.info(f"[8502_STAGE3] {self.coin} ROI={current_roi:.2f}, ATR={relative_atr:.2f}, drawdown_tolerance={drawdown_pct*100:.0f}%, stop={new_tsl:.4f}")
        
        # ───────────────────────────────────────────────────────────────────────
        # Stage 2: ROI ≥ 100% → 止损锁定在 50% 利润处
        # ───────────────────────────────────────────────────────────────────────
        elif current_roi >= self.stage2_roi:
            half_profit_price = ep + sd * 0.5 if pos.side == Side.LONG else ep - sd * 0.5
            new_tsl = half_profit_price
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
                logger.info(f"[8502_STAGE2] {self.coin} ROI={current_roi:.2f} >= 100%, locked profit at 50%: {new_tsl:.4f}")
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
                logger.info(f"[8502_STAGE2] {self.coin} ROI={current_roi:.2f} >= 100%, locked profit at 50%: {new_tsl:.4f}")
        
        # ───────────────────────────────────────────────────────────────────────
        # Stage 1: ROI ≥ 50% → 止损移到开仓价 (Break-even)
        # ───────────────────────────────────────────────────────────────────────
        elif current_roi >= self.stage1_roi:
            new_tsl = ep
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
                logger.info(f"[8502_STAGE1] {self.coin} ROI={current_roi:.2f} >= 50%, moved stop to break-even {new_tsl:.4f}")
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
                logger.info(f"[8502_STAGE1] {self.coin} ROI={current_roi:.2f} >= 50%, moved stop to break-even {new_tsl:.4f}")
        
        # ───────────────────────────────────────────────────────────────────────
        # Stage 0: ROI < 50% → 正常追踪止损 (trail_step 步长)
        # ───────────────────────────────────────────────────────────────────────
        elif current_roi >= self.trail_step:
            new_tsl = ep + (current_r - self.trail_step) * sd if pos.side == Side.LONG else ep - (current_r - self.trail_step) * sd
            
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

        # [Harvest_V2] MAX_RR 止盈：当ROI达到 max_rr 时，执行80%减仓
        # 剩下20%仓位止损锁定在 max_rr - 1.0R (即回落1个R必平)
        if pos.best_r >= self.max_rr and not getattr(pos, '_max_rr_harvested', False):
            close_price = bar.close
            # 按实际平仓价计算 PnL (R单位)
            if pos.side == Side.LONG:
                pr = (close_price - ep) / sd
            else:
                pr = (ep - close_price) / sd
            exit_cost_r = ep * pos.cost_per_side / sd
            pr -= exit_cost_r
            # 80% 仓位部分平仓事件 (不清除持仓)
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

        return events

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
        self._position = None
        return evt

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
            
            # 距离80%保证金亏损线的R值
            margin_loss_r = self.max_margin_loss_ratio / self.risk_pct if self.risk_pct > 0 else 999
            margin_loss_pct = (current_r / margin_loss_r * 100) if margin_loss_r > 0 else 0
            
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
                "margin_loss_r": round(margin_loss_r, 4),
                "current_r": round(current_r, 4),
                "drawdown_distance_r": round(drawdown_distance_r, 4),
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
            "indicators": {
                "omega": round(self._cur_omega, 4) if not math.isnan(self._cur_omega) else None,
                "vol_ratio": round(self._cur_vol_ratio, 4) if not math.isnan(self._cur_vol_ratio) else None,
                "kappa_mom5": round(self._cur_kappa_mom5, 6),
                "atr": round(self._cur_atr, 8) if not math.isnan(self._cur_atr) else None,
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

    def confirm_flatten_complete(self) -> None:
        """确认平仓完成，用于解除防双向开单锁定"""
        self._force_flatten_pending = False
        self._last_flatten_ts = 0.0  # 重置，允许新开仓
