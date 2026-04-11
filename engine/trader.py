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
from collections import deque
from dataclasses import dataclass, field, asdict
from enum import Enum
from pathlib import Path
from typing import Optional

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

    # 追踪止损更新
    new_trail_stop: float = 0.0    # 新追踪止损价
    best_r: float = 0.0           # 最大有利偏移 (R)

    # 信号层诊断
    omega: float = 0.0
    vol_ratio: float = 0.0
    kappa_mom5: float = 0.0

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
    cost_per_side: float = 0.0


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

        # 当前根指标 (用于诊断输出)
        self._cur_omega: float = 0.0
        self._cur_vol_ratio: float = 0.0
        self._cur_kappa_mom5: float = 0.0
        self._cur_atr: float = float("nan")

    @classmethod
    def from_config(cls, config_path: str, coin: str = "") -> "V4LiveTrader":
        """从 JSON 配置文件创建 Trader 实例"""
        with open(config_path, "r") as f:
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
        events: list[TradeEvent] = []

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
    # 指标更新 (增量计算, 与回测 precompute 一致)
    # ─────────────────────────────────────────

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
        if self._amp_buf.ready and self._vol_buf.total > 0:
            kappa = self._amp_buf.total / self._vol_buf.total
            theoretical = bar.volume * kappa
            if theoretical > 0:
                omega = amp / theoretical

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
            return Side.SHORT
        elif alert_low:
            if self.use_kappa_filter:
                km = self._cur_kappa_mom5
                if not math.isnan(km) and km < 0:
                    reason = f"Kappa_Filter_Rejected (kappa_mom5={km:.6f} < 0)"
                    logger.info(f"[{self.coin}_V5: ENTRY_REJECTED | Reason: {reason}")
                    return None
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

        # 创建持仓
        self._position = OpenPosition(
            side=side,
            entry_bar=self._bar_idx,
            entry_price=ep,
            entry_price_raw=ep_raw,
            stop_loss=sl,
            risk_distance=sd,
            best_r=0.0,
            cost_per_side=self.cost_per_side,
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
            position_risk_pct=self.risk_pct,
            omega=round(self._cur_omega, 4) if not math.isnan(self._cur_omega) else 0.0,
            vol_ratio=round(self._cur_vol_ratio, 4) if not math.isnan(self._cur_vol_ratio) else 0.0,
            kappa_mom5=round(self._cur_kappa_mom5, 6),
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
        
        # 输出退出状态监视器日志
        logger.info(f"[Active] {self.coin}_V5: HOLDING | Target_1.0R: {target_1r:.2f} | Current_HWM_Drawdown: {current_hwm_drawdown:.1f}% (Threshold: 20%)")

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

        # 2. Trailing stop 更新
        if cr > pos.best_r:
            pos.best_r = cr
            # 当盈利超过 1.5 倍 ATR 时，将止损位强制移到开仓价（保本）
            if pos.best_r >= 1.5:
                if pos.side == Side.LONG:
                    new_tsl = ep  # 移到开仓价
                    if new_tsl > pos.stop_loss:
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
                else:
                    new_tsl = ep  # 移到开仓价
                    if new_tsl < pos.stop_loss:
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
            elif pos.best_r >= self.trail_step:
                if pos.side == Side.LONG:
                    new_tsl = ep + (pos.best_r - self.trail_step) * sd
                    if new_tsl > pos.stop_loss:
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
                else:
                    new_tsl = ep - (pos.best_r - self.trail_step) * sd
                    if new_tsl < pos.stop_loss:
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

        # 3. Max R:R cap
        if pos.best_r >= self.max_rr:
            pr = self.max_rr - self.trail_step
            exit_cost_r = ep * pos.cost_per_side / sd
            pr -= exit_cost_r
            close_price = ep + self.max_rr * sd if pos.side == Side.LONG else ep - self.max_rr * sd
            events.append(self._close_event(
                bar, EventType.CLOSE_MAX_RR, close_price, pr, hold_bars,
            ))
            return events

        # 4. 超时平仓 (与回测一致: range(eb, eb+max_hold) 最后一根是 eb+max_hold-1)
        if hold_bars >= self.max_hold_bars - 1:
            if pos.side == Side.LONG:
                pr = (bar.close - ep) / sd
            else:
                pr = (ep - bar.close) / sd
            exit_cost_r = ep * pos.cost_per_side / sd
            pr -= exit_cost_r
            events.append(self._close_event(
                bar, EventType.CLOSE_TIMEOUT, bar.close, pr, hold_bars,
            ))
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
            pos_dict = {
                "side": p.side.value,
                "entry_bar": p.entry_bar,
                "entry_price": round(p.entry_price, 8),
                "stop_loss": round(p.stop_loss, 8),
                "risk_distance": round(p.risk_distance, 8),
                "best_r": round(p.best_r, 4),
                "hold_bars": self._bar_idx - p.entry_bar,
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
        }

    def force_flatten(self) -> None:
        """强制平仓"""
        self._position = None
        self._last_exit_bar = self._bar_idx
