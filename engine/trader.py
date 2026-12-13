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
import os
import time
import uuid
from collections import deque
from dataclasses import dataclass, field, asdict
from enum import Enum
from pathlib import Path
from typing import Any, Optional

# Alpha Override imports
from engine.alpha_override import check_alpha_override, BTCDirectionManager
from engine.exit_audit import exit_auditor
from engine.adx_wilder import AdxWilder


def kappa_mom5_blocks(km: float, *, side: str) -> bool:
    """Near-zero kappa is no information, not a veto."""
    if math.isnan(km):
        return False
    try:
        eps = float(os.environ.get("V5_KAPPA_MOM5_EPS", "1e-6") or 1e-6)
    except (TypeError, ValueError):
        eps = 1e-6
    if abs(float(km)) <= max(0.0, eps):
        return False
    sd = str(side or "").upper()
    if sd in {"SHORT", "SELL"}:
        return km > 0.0
    if sd in {"LONG", "BUY"}:
        return km < 0.0
    return False


from engine.exit_guards import (
    btc_reversal_confirmed_against,
    counter_trend_be_min_r,
    effective_margin_exit_cap,
    ghost_guard_action,
    ghost_guard_confirm_bars,
    ghost_guard_exempt_omega,
    hold_with_trend,
    stop_is_profit_lock,
)
from engine.learning_loop import learning_loop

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
    CLOSE_GHOST_GUARD = "CLOSE_GHOST_GUARD"
    CLOSE_DRAWDOWN_TP = "CLOSE_DRAWDOWN_TP"
    CLOSE_LOGIC_KILL = "CLOSE_LOGIC_KILL"
    CLOSE_TIME_DECAY = "CLOSE_TIME_DECAY"
    CLOSE_TREND_INVALIDATE = "CLOSE_TREND_INVALIDATE"
    CLOSE_HERMES_STOPLOSS = "CLOSE_HERMES_STOPLOSS"
    CLOSE_HERMES_TAKEPROFIT = "CLOSE_HERMES_TAKEPROFIT"
    CLOSE_BTC_REVERSAL = "CLOSE_BTC_REVERSAL"
    REDUCE_BTC_REVERSAL = "REDUCE_BTC_REVERSAL"
    CLOSE_BTC_DIR_REVERSAL = "CLOSE_BTC_DIR_REVERSAL"
    REDUCE_BTC_DIR_REVERSAL = "REDUCE_BTC_DIR_REVERSAL"
    CLOSE_TURN_FOLLOW = "CLOSE_TURN_FOLLOW"
    REDUCE_PRINCIPAL_OUT = "REDUCE_PRINCIPAL_OUT"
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

    @property
    def timestamp_ms(self) -> int:
        try:
            return int(float(self.timestamp))
        except Exception:
            return 0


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
    signal_tier: str = ""
    # "" / MR = mean-reversion world; TREND = Adaptive Router trend world
    engine_source: str = ""
    regime: str = ""
    breakout_price: float = 0.0
    entry_mode: str = ""
    # Audit only. check_open still reads entry_mode.
    entry_source: str = ""
    impulse_switch_side: str = ""
    rs_fill: bool = False
    target_notional_usd: float = 0.0
    target_quantity: float = 0.0
    target_leverage: int = 0
    sizing_source: str = ""
    trend_event_id: str = ""
    decision_revision: str = ""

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
    best_gain_pct: float = 0.0 # 峰值保证金收益率（%），与 Hermes / profit_protect 同口径
    position_qty: float = 0.0
    cost_per_side: float = 0.0
    entry_time: float = 0.0     # 开仓时间戳
    confirmed: bool = False     # 交易所成交确认
    engine_source: str = ""
    regime: str = ""
    breakout_price: float = 0.0
    entry_mode: str = ""
    origin_engine: str = ""
    management_mode: str = ""
    manual_custody: bool = False
    position_contract_id: str = ""
    entry_regime_at_open: str = ""
    initial_invalidation_price: float = 0.0
    entry_mode_at_open: str = ""
    entry_direction: str = ""
    permission_snapshot_id: str = ""
    portfolio_regime_at_open: str = ""
    confirmation_source_at_open: str = ""
    strategy_version: str = ""
    opened_at: float = 0.0
    fast_transition_id: str = ""

    # 背离检测状态 (GHOST_GUARD 防御模式)
    divergence_detected: bool = False       # 是否检测到背离
    divergence_bars_count: int = 0          # 背离持续 K 线数
    tight_trail_mode: bool = False          # 是否启用紧凑追踪 (0.1R)
    tight_trail_step: float = 0.1           # 紧凑追踪步长 (0.1R)
    guard_activation_bar: int = -1          # 激活防御模式的 K 线序号
    btc_reversal_reduced: bool = False
    btc_dir_reversal_acted: bool = False
    turn_be_since: float = 0.0
    market_relation: str = ""
    exit_governor: str = ""
    _max_rr_harvested: bool = False
    remaining_ratio: float = 1.0


def apply_remaining_close(
    remaining_ratio: float,
    full_r: float,
    close_ratio: float,
) -> tuple[float, float]:
    """Slice R of this event and the leftover ratio.

    ``full_r`` is the R if 100% of the *original* risk unit closed at this price.
    """
    rem = max(0.0, min(1.0, float(remaining_ratio if remaining_ratio is not None else 1.0)))
    cr = max(0.0, min(1.0, float(close_ratio or 0.0)))
    return rem * cr * float(full_r), rem * (1.0 - cr)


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
    def count(self) -> int:
        return self._count

    @property
    def ready(self) -> bool:
        return self._count >= self.window

    def ready_for(self, min_periods: int) -> bool:
        need = max(1, int(min_periods or self.window))
        return self._count >= min(need, self.window)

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
        use_adx_filter: bool = False,
        adx_threshold: float = 25.0,
        # κ/Ω 窗口
        kappa_window: int = 480,
        # [8502-Elite] Lock-in Ladder 阶梯追踪参数
        stage1_roi: float = 0.5,
        stage2_roi: float = 1.0,
        stage3_roi: float = 2.0,
    ) -> None:
        self.coin = coin

        # 信号层参数
        self.omega_low = omega_low
        self.omega_high = omega_high
        self.edge_thr = edge_thr
        self.use_kappa_filter = use_kappa_filter
        self.use_adx_filter = bool(use_adx_filter)
        self.adx_threshold = float(adx_threshold or 25.0)
        self.vol_max = vol_max

        # 出场层参数
        self.atr_sl = atr_sl
        self.atr_period = atr_period
        self.trail_step = trail_step
        self.max_rr = max_rr
        self.cooldown = cooldown
        try:
            _cb = int(confirm_bars or 0)
        except (TypeError, ValueError):
            _cb = 1
        if _cb < 1:
            logger.warning("[%s] confirm_bars=%s invalid (lookahead); clamped to 1", coin, confirm_bars)
            _cb = 1
        self.confirm_bars = _cb
        self.max_hold_bars = max_hold_bars
        self.risk_pct = risk_pct
        self.cost_per_side = cost_per_side
        
        # Zero-Liquidation 防爆仓参数
        # System hard top: 60% margin loss (Hermes soft-hard is 40% via env).
        try:
            self.max_margin_loss_ratio = float(os.environ.get("V5_MAX_MARGIN_LOSS_RATIO", "0.6") or 0.6)
        except Exception:
            self.max_margin_loss_ratio = 0.6
        if self.max_margin_loss_ratio <= 0 or self.max_margin_loss_ratio > 1.0:
            self.max_margin_loss_ratio = 0.6
        self.live_leverage: int = 0       # 实际交易所杠杆 (由 main_v5 在开仓时设置)
        # replay by default so backtests/strategy_chain cannot poison live audit files
        self.audit_source: str = "replay"
        self._last_liquidation_check_ts: float = 0.0
        
        # [8502-Elite] Lock-in Ladder 参数 (可从 exit_rules 配置, 默认 0.5/1.0/2.0)
        self.stage1_roi = stage1_roi   # Stage 1: ROI ≥ 此值 → 移到开仓价
        self.stage2_roi = stage2_roi   # Stage 2: ROI ≥ 此值 → 锁定 50% 利润
        self.stage3_roi = stage3_roi   # Stage 3: ROI ≥ 此值 → 启动动态追踪
        # Optional mark-price profit protect (exit_rules.profit_protect)
        self.profit_protect: dict = {}
        self._last_mark_trail_ts: float = 0.0
        
        # ATR 自适应参数
        self._atr_24h_mean: float = 0.0  # 24h ATR 均值
        self._atr_history: deque[float] = deque(maxlen=24 * 20)  # 20天 ATR 历史
        self.volatility_high_threshold = 1.3   # 高波动阈值
        self.volatility_low_threshold = 0.7    # 低波动阈值
        
        # [Dynamic-Gearbox] 动态变速箱参数
        self._btc_direction_cache: str = "NONE"
        self.signal_tier: str = "B"  # S/A/B 等级
        
        # GHOST_GUARD 防御模式参数 (背离检测 + 阶梯化离场)
        self.divergence_confirm_bars: int = ghost_guard_confirm_bars(3)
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
        self._resume_vols: deque[float] = deque(maxlen=40)
        self._resume_up: deque[bool | None] = deque(maxlen=2)
        self._h_4h_buf = RollingBuffer(80)   # 4H high (shift(1))
        self._l_4h_buf = RollingBuffer(80)   # 4H low (shift(1))
        self._kappa_hist: deque[float] = deque(maxlen=5) # κ 短期历史 (5根)
        self._adx_tracker = AdxWilder(14)
        self._cur_adx: float = float("nan")
        self._cur_pdi: float = float("nan")
        self._cur_mdi: float = float("nan")

        # ATR
        self._tr_buf = RollingBuffer(atr_period)
        self._prev_close: Optional[float] = None

        # 状态
        self._bar_idx: int = -1
        self._position: Optional[OpenPosition] = None
        self._last_exit_bar: int = -999999
        self._pending_signal_bar: int = -1
        self._pending_signal_side: Optional[Side] = None
        self._pending_omega: float = float("nan")
        self._pending_tier: str = ""
        self._pending_stage: str = ""  # CREATED | WAITING | SUSPENDED | CONFIRMED | EXPIRED
        self._pending_signal_id: str = ""
        self._pending_bar_ts_ms: int = 0
        self._pending_origin_engine: str = "MR"
        self._pending_entry_mode: str = "MR_EDGE"
        self._pending_entry_source: str = ""
        self._pending_impulse_switch_side: str = ""
        self._pending_sizing_source: str = ""
        self._pending_rs_fill: bool = False
        self._signal_entry_mode: str = "MR_EDGE"
        self._pending_created_at: float = 0.0
        self._pending_required_confirm_bars: int = 0
        self._pending_expires_at: float = 0.0
        self._pending_portfolio_snapshot_version: str = ""
        # SUSPENDED_REGIME 软暂停：确认进度单独计数（暂停期间不推进），复用
        # PortfolioRegime 离开RANGE 的连续确认窗口作为宽限长度。
        self._pending_confirm_count: int = 0
        self._pending_suspended_bars: int = 0
        self._pending_suspend_reason: str = ""
        self._pending_ref_price: float = float("nan")
        self._pending_ref_atr: float = float("nan")
        self._pending_zone_low: float = 0.0
        self._pending_zone_high: float = 0.0
        self._pending_intent_id: str = ""
        self._pending_client_order_id: str = ""
        self._last_seen_bar_ts_ms: int = 0
        self._bar_ts_advanced: bool = True
        self._last_open_block_reason: str = ""
        self._last_try_open_stage: str = ""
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

        # 1H trend history (momentum / breadth) + optional shadow DC hook
        self._trend_bars_1h: deque[Bar] = deque(maxlen=24 * 30)
        self._trend_3m_bucket: list[Bar] = []
        self._shadow_dc_enabled: bool = str(
            os.environ.get("V5_SHADOW_DC_ENABLE", "0") or "0"
        ).strip().lower() in {"1", "true", "yes", "y", "on"}
        self._router_decision = None
        self._router_classify_hook = None
        self._router_enforce_override = None
        from engine.htf_structure import HtfStructureTracker
        self._htf = HtfStructureTracker()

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

        inst = cls(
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
            use_adx_filter=bool(sig.get("adx_filter", False)),
            adx_threshold=float(sig.get("adx_threshold", 25.0) or 25.0),
            stage1_roi=float(ex.get("stage1_roi", 0.5)),
            stage2_roi=float(ex.get("stage2_roi", 1.0)),
            stage3_roi=float(ex.get("stage3_roi", 2.0)),
        )
        pp = ex.get("profit_protect")
        if isinstance(pp, dict) and pp:
            inst.profit_protect = dict(pp)
        return inst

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
        try:
            self._cur_ts_ms = int(getattr(bar, "timestamp", 0) or 0)
        except Exception:
            self._cur_ts_ms = 0
        prev_ts = int(getattr(self, "_last_seen_bar_ts_ms", 0) or 0)
        cur_ts = int(getattr(self, "_cur_ts_ms", 0) or 0)
        # bar_ts not advancing: do not mint a new signal_id (replay/stale feed).
        self._bar_ts_advanced = (cur_ts <= 0) or (cur_ts > prev_ts)
        if cur_ts > prev_ts:
            self._last_seen_bar_ts_ms = cur_ts
        self._bar_idx += 1
        self._cur_price = bar.close  # 更新当前价格
        events: list[TradeEvent] = []
        try:
            from engine.orthogonal.mr_premise_ledger import resolve_on_bar
            resolve_on_bar(
                str(self.coin or ""),
                int(getattr(self, "_cur_ts_ms", 0) or 0),
                float(bar.close),
                float(bar.high),
                float(bar.low),
            )
        except Exception:
            pass

        # 0. 更新EMA趋势指标
        self._update_ema(bar.close)

        # 1. 更新指标 (信号生成的基础)
        self._update_indicators(bar)
        try:
            self._htf.on_bar(
                timestamp=getattr(bar, "timestamp", 0),
                open_=float(bar.open),
                high=float(bar.high),
                low=float(bar.low),
                close=float(bar.close),
                volume=float(bar.volume),
            )
        except Exception:
            pass
        if str(self.coin or "").upper() == "BTC":
            try:
                from engine.live.btc_observer import feed_from_trader
                feed_from_trader(self, bar)
            except Exception:
                pass

        # 1b. Classify BEFORE either engine can open (router is the only world selector).
        self._refresh_router_decision()

        # 2. 检查持仓管理 (监控→止盈止亏)
        if self._position is not None:
            pos_events = self._manage_position(bar)
            events.extend(pos_events)

        # 3. confirm-bar SM: CREATED → WAITING → SUSPENDED? → CONFIRMED/EXPIRED.
        # Unique candidate is frozen at arm time. Do NOT reset _pending_signal_bar
        # on the due bar (same-bar _check_signal re-arm was the overwrite latch).
        sm_events, confirm_resolved = self._confirm_state_machine(bar)
        events.extend(sm_events)

        # 4. 生成新信号 (仅 RANGE 世界；非 RANGE 不进入 _try_open / pending)
        if (
            self._position is None
            and self._pending_signal_bar < 0
            and (not confirm_resolved)
            and self._mr_open_permitted()
            and (not self._market_data_blocks_new_signal())
        ):
            signal = self._check_signal(bar)
            if signal is not None:
                # confirm_bars>=1: signal on bar close → entry later bar open (no lookahead).
                self._arm_pending(signal)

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

    def get_symbol_bias(self) -> str:
        """本币趋势：BULLISH / BEARISH / FLAT（与 BTCDirectionManager 同词表）。"""
        price = float(getattr(self, "_cur_price", 0.0) or 0.0)
        ema200 = float(getattr(self, "_ema_200", 0.0) or 0.0)
        ema50 = float(getattr(self, "_ema_50", 0.0) or 0.0)
        if price <= 0.0 or ema200 <= 0.0:
            return "FLAT"
        dist = (price - ema200) / ema200
        aligned_up = ema50 <= 0.0 or ema50 >= ema200
        aligned_dn = ema50 <= 0.0 or ema50 <= ema200
        if dist > 0.005 and aligned_up:
            return "BULLISH"
        if dist < -0.005 and aligned_dn:
            return "BEARISH"
        return "FLAT"

    def _update_trend_history(self, bar: Bar) -> None:
        """Accumulate 3m bars into rolling 1h trend history when 1h feed is absent."""
        if bar is None:
            return
        self._trend_3m_bucket.append(bar)
        # 20 x 3m ≈ 1h
        if len(self._trend_3m_bucket) < 20:
            return
        bucket = self._trend_3m_bucket[:20]
        self._trend_3m_bucket = self._trend_3m_bucket[20:]
        try:
            o = float(bucket[0].open)
            h = max(float(b.high) for b in bucket)
            l = min(float(b.low) for b in bucket)
            c = float(bucket[-1].close)
            v = float(sum(float(b.volume) for b in bucket))
            ts = str(getattr(bucket[0], "timestamp", "") or "")
            self._trend_bars_1h.append(Bar(timestamp=ts, open=o, high=h, low=l, close=c, volume=v))
        except Exception:
            return

    def seed_trend_bars_1h(self, bars: list[Bar] | None) -> None:
        """Seed / replace 1h trend bars used by momentum breadth managers."""
        self._trend_bars_1h.clear()
        for b in bars or []:
            if b is None:
                continue
            self._trend_bars_1h.append(b)

    def get_trend_bars_1h(self) -> list[Bar]:
        return list(self._trend_bars_1h)

    def _execution_confirm_bars(self) -> int:
        """Bars after signal bar before entry (parity with backtest signal_to_entry_bar)."""
        base = 1 if int(self.confirm_bars or 0) <= 0 else int(self.confirm_bars)
        from engine.live.open_quality import live_confirm_bars

        n = live_confirm_bars(
            base,
            tier=str(getattr(self, "_pending_tier", "") or self.signal_tier or ""),
            omega=float(getattr(self, "_pending_omega", float("nan"))),
        )
        return max(1, int(n or 0))

    def _pnl_r_at_stop(self, pos: OpenPosition, exit_price: float) -> float:
        """R at the stop price, not from MFE / trail_step."""
        sd = float(getattr(pos, "risk_distance", 0.0) or 0.0)
        ep = float(getattr(pos, "entry_price", 0.0) or 0.0)
        if sd <= 0:
            return 0.0
        if pos.side == Side.LONG:
            pr = (float(exit_price) - ep) / sd
        else:
            pr = (ep - float(exit_price)) / sd
        pr -= ep * float(getattr(pos, "cost_per_side", 0.0) or 0.0) / sd
        return pr

    def effective_confirm_bars(self) -> int:
        return self._execution_confirm_bars()

    def _pending_upsert(self) -> None:
        try:
            from engine.live.confirm_queue import upsert_from_trader
            upsert_from_trader(self)
        except Exception:
            pass

    def _confirm_supervise(self) -> tuple[str, str]:
        """确认期 regime 监督: ("OK","") | ("SUSPEND",tag) | ("HARD",tag).

        HARD(立即过期): BTC/数据 UNKNOWN、组合确认进入 TREND、BTC Shock。
        SUSPEND(软暂停): 单次 TRANSITION / bridge 中 —— 不计数、不清零、不下单。
        """
        try:
            from engine.orthogonal.runtime import last_portfolio_decision
            pd = last_portfolio_decision()
        except Exception:
            pd = None
        if pd is None:
            # 离线/回测/无 orthogonal 运行时：无组合层可监督，交由 due 权限判定
            return ("OK", "")
        from engine.orthogonal.constants import (
            ENGINE_MR,
            ENGINE_TREND,
            REASON_BTC_DATA_UNKNOWN,
            REASON_STARTUP_WARMUP_INCOMPLETE,
        )
        reasons = {str(x) for x in (getattr(pd, "reason_codes", ()) or ())}
        if REASON_BTC_DATA_UNKNOWN in reasons:
            return ("HARD", "BTC_DATA_UNKNOWN")
        # Warmup-forced NONE/UNKNOWN is not a live regime change. Hold the
        # unique candidate until STARTUP completes, then re-read the snapshot.
        if REASON_STARTUP_WARMUP_INCOMPLETE in reasons:
            return ("SUSPEND", "STARTUP_WARMUP")
        eng = str(getattr(pd, "portfolio_engine", "") or "").upper()
        raw = str(getattr(pd, "raw_regime", "") or "").upper()
        if eng == ENGINE_TREND:
            if self._pending_is_with_portfolio_trend():
                return ("OK", "")
            return ("HARD", "TREND_CONFIRMED")
        if eng == ENGINE_MR:
            return ("OK", "")
        # engine=NONE：raw UNKNOWN 属数据不完整，硬失效；其余按软转换挂起
        if raw == "UNKNOWN":
            return ("HARD", "REGIME_DATA_UNKNOWN")
        try:
            from engine.orthogonal.runtime import get_runtime
            sst = getattr(getattr(get_runtime(), "shock", None), "state", None)
            if sst is not None and str(getattr(sst, "phase", "")) == "CONFIRMED" and str(
                getattr(sst, "state", "")
            ).upper() in {"SHOCK_UP", "SHOCK_DOWN", "UP_SHOCK", "DOWN_SHOCK"}:
                return ("HARD", "BTC_SHOCK")
        except Exception:
            pass
        return ("SUSPEND", f"TRANSITION({raw or 'BRIDGE'})")

    def _pending_is_with_portfolio_trend(self) -> bool:
        """True when the armed confirm is the same way as the TREND book."""
        side = self._pending_signal_side
        if side is None:
            return False
        sd = "LONG" if side == Side.LONG else ("SHORT" if side == Side.SHORT else "")
        if sd not in {"LONG", "SHORT"}:
            return False
        try:
            from engine.orthogonal.constants import (
                ENGINE_TREND,
                PR_MAJOR_TREND_DOWN,
                PR_MAJOR_TREND_UP,
                PR_TREND_DOWN,
                PR_TREND_UP,
            )
            from engine.orthogonal.runtime import last_portfolio_decision
            pd = last_portfolio_decision()
        except Exception:
            return False
        if pd is None:
            return False
        if str(getattr(pd, "portfolio_engine", "") or "").upper() != ENGINE_TREND:
            return False
        want = str(getattr(pd, "portfolio_direction", "") or "").upper()
        if want not in {"LONG", "SHORT"}:
            raw = str(
                getattr(pd, "portfolio_regime", "")
                or getattr(pd, "raw_regime", "")
                or ""
            ).upper()
            if raw in {PR_TREND_UP, PR_MAJOR_TREND_UP, "STRONG_UP", "TREND_UP"}:
                want = "LONG"
            elif raw in {PR_TREND_DOWN, PR_MAJOR_TREND_DOWN, "STRONG_DOWN", "TREND_DOWN"}:
                want = "SHORT"
        return bool(want) and sd == want

    def _suspend_grace_bars(self) -> int:
        """宽限长度复用 PortfolioRegime 离开RANGE 的连续确认窗口（bridge 滞回）。"""
        src = ""
        try:
            from engine.orthogonal.runtime import last_portfolio_decision
            pd = last_portfolio_decision()
            src = str(getattr(pd, "confirmation_source", "") or "")
        except Exception:
            src = ""
        try:
            from engine.orthogonal.portfolio_regime import _bridge_bars
            return max(1, int(_bridge_bars(src)))
        except Exception:
            return 2 if str(src).upper() == "FAST" else 5

    def _revalidate_after_suspend(self, bar: Any) -> tuple[bool, str]:
        """恢复前重验：K线在推进、BTC 数据非 STALE/UNKNOWN、价格未离开设置区、omega 有效。"""
        import math as _math
        if not bool(getattr(self, "_bar_ts_advanced", True)):
            return (False, "DATA_STALE_AFTER_SUSPEND")
        try:
            from engine.orthogonal.constants import BTC_Q_STALE, BTC_Q_UNKNOWN
            from engine.orthogonal.btc_quality import get_btc_quality
            q = str(get_btc_quality().state.quality or "").upper()
            if q in {BTC_Q_STALE, BTC_Q_UNKNOWN}:
                return (False, "DATA_UNKNOWN_AFTER_SUSPEND")
        except Exception:
            pass
        ref = float(getattr(self, "_pending_ref_price", float("nan")) or float("nan"))
        ref_atr = float(getattr(self, "_pending_ref_atr", float("nan")) or float("nan"))
        px = float(getattr(bar, "close", float("nan")) or float("nan"))
        if _math.isfinite(ref) and _math.isfinite(px) and ref > 0 and px > 0:
            zone = self.atr_sl * ref_atr if (_math.isfinite(ref_atr) and ref_atr > 0) else abs(ref) * 0.02
            if zone <= 0 or abs(px - ref) > zone:
                return (False, "SETUP_ZONE_LEFT")
        cur_om = float(getattr(self, "_cur_omega", 0.0) or 0.0)
        om_min = float(os.environ.get("V5_OPEN_MIN_OMEGA", "1.0") or 1.0)
        try:
            om_max = float(os.environ.get("V5_OPEN_MAX_OMEGA", "25") or 25)
        except Exception:
            om_max = 25.0
        if cur_om < om_min:
            return (False, "OMEGA_DECAYED")
        if cur_om > om_max:
            return (False, "OMEGA_SPIKE")
        return (True, "")

    def _confirm_state_machine(self, bar: Any) -> tuple[list, bool]:
        events: list = []
        confirm_resolved = False
        if self._pending_signal_bar < 0:
            return (events, confirm_resolved)
        st = str(getattr(self, "_pending_stage", "") or "")
        if st in {"", "CREATED"}:
            self._pending_stage = "WAITING"
        need = self._execution_confirm_bars()

        # TTL 硬上限（确认等待窗口）。
        exp = float(getattr(self, "_pending_expires_at", 0.0) or 0.0)
        if exp > 0 and time.time() > exp and st not in {"CONFIRMED"}:
            self._last_open_block_reason = "EXPIRED(TTL)"
            logger.info("[%s_V5: ENTRY_REJECTED | Reason: %s", self.coin, self._last_open_block_reason)
            self._clear_pending(stage="EXPIRED")
            self._pending_upsert()
            return (events, confirm_resolved)

        # A confirmed direction is valid only on its due decision bar.  Keeping
        # it across later 3m bars lets a candidate rejected by selection or a
        # last-mile gate reopen after the original edge/direction has vanished.
        if st == "CONFIRMED":
            armed_bar = int(getattr(self, "_pending_signal_bar", -1))
            waited_bars = int(self._bar_idx) - armed_bar
            if armed_bar >= 0 and waited_bars > max(need, 1):
                self._last_open_block_reason = "EXPIRED(CONFIRMED_BAR_STALE)"
                logger.info(
                    "[%s_V5: ENTRY_REJECTED | Reason: %s waited=%d need=%d",
                    self.coin,
                    self._last_open_block_reason,
                    waited_bars,
                    max(need, 1),
                )
                self._clear_pending(stage="EXPIRED")
                self._pending_upsert()
                return (events, confirm_resolved)

        sup_state, sup_tag = self._confirm_supervise()
        if sup_state == "HARD":
            self._last_open_block_reason = f"EXPIRED({sup_tag})"
            logger.info("[%s_V5: ENTRY_REJECTED | Reason: %s", self.coin, self._last_open_block_reason)
            self._clear_pending(stage="EXPIRED")
            self._pending_upsert()
            return (events, confirm_resolved)

        if sup_state == "SUSPEND":
            # 软转换：停计数、不清零、不下单；超过组合层离开RANGE确认窗口才过期
            self._pending_stage = "SUSPENDED"
            self._pending_suspend_reason = sup_tag
            if str(sup_tag) == "STARTUP_WARMUP":
                # Restore/startup latch: do not burn bridge grace. CONFIRMED
                # must re-enter _try_open after warmup, not HARD-expire here.
                logger.info(
                    "[%s_V5: CONFIRM_SUSPENDED | %s progress=%d/%d",
                    self.coin, sup_tag,
                    int(getattr(self, "_pending_confirm_count", 0) or 0), int(max(need, 1)),
                )
                self._pending_upsert()
                return (events, confirm_resolved)
            self._pending_suspended_bars = int(getattr(self, "_pending_suspended_bars", 0) or 0) + 1
            grace = self._suspend_grace_bars()
            if self._pending_suspended_bars > grace:
                self._last_open_block_reason = "EXPIRED(REGIME_CHANGED)"
                logger.info(
                    "[%s_V5: ENTRY_REJECTED | Reason: %s (suspended %d>%d)",
                    self.coin, self._last_open_block_reason,
                    int(self._pending_suspended_bars), int(grace),
                )
                self._clear_pending(stage="EXPIRED")
                self._pending_upsert()
                return (events, confirm_resolved)
            logger.info(
                "[%s_V5: CONFIRM_SUSPENDED | %s %d/%d progress=%d/%d",
                self.coin, sup_tag,
                int(self._pending_suspended_bars), int(grace),
                int(getattr(self, "_pending_confirm_count", 0) or 0), int(max(need, 1)),
            )
            self._pending_upsert()
            return (events, confirm_resolved)

        # OK：恢复或正常推进
        resumed = st == "SUSPENDED"
        if resumed:
            ok, rj = self._revalidate_after_suspend(bar)
            if not ok:
                self._last_open_block_reason = f"EXPIRED({rj})"
                logger.info("[%s_V5: ENTRY_REJECTED | Reason: %s", self.coin, self._last_open_block_reason)
                self._clear_pending(stage="EXPIRED")
                self._pending_upsert()
                return (events, confirm_resolved)
            self._pending_suspended_bars = 0
            self._pending_suspend_reason = ""
            self._pending_stage = "WAITING"
            logger.info("[%s_V5: CONFIRM_RESUMED | revalidated ok progress=%d/%d",
                        self.coin, int(getattr(self, "_pending_confirm_count", 0) or 0), int(max(need, 1)))

        # 进度只在非暂停的已收盘K线上推进（与历史 bar_idx-arm 计数等价）
        self._pending_confirm_count = int(getattr(self, "_pending_confirm_count", 0) or 0) + 1

        if int(self._pending_confirm_count) >= max(need, 1):
            self._pending_stage = "CONFIRMED"
            confirm_resolved = True
            if self._mr_open_permitted():
                if self._pending_is_with_portfolio_trend():
                    self._pending_origin_engine = "TREND"
                open_evt = self._try_open(bar)
                if open_evt:
                    events.append(open_evt)
                    if self._position is not None:
                        pos_events = self._manage_position(bar)
                        events.extend(pos_events)
                else:
                    # Due bar failed: reject and void now. A later bar must not
                    # reuse this confirm as CONFIRMED_BAR_STALE, and this bar
                    # must not arm a replacement (confirm_resolved stays true).
                    if not str(getattr(self, "_last_open_block_reason", "") or ""):
                        self._last_open_block_reason = "TryOpenFailed"
                    if not str(getattr(self, "_last_try_open_stage", "") or ""):
                        self._last_try_open_stage = "TRY_OPEN"
                    logger.info(
                        "[%s_V5: TRY_OPEN_FAIL | stage=%s reason=%s",
                        self.coin,
                        getattr(self, "_last_try_open_stage", ""),
                        self._last_open_block_reason,
                    )
                    logger.info(
                        "[%s_V5: ENTRY_REJECTED | Reason: %s",
                        self.coin,
                        self._last_open_block_reason,
                    )
                    self._clear_pending(stage="EXPIRED")
            else:
                # CONFIRMED is not a license to bypass current PortfolioEngine=NONE.
                # 到达 due 时仍不允许 → 视为软转换继续挂起（不再立即作废）。
                sup2, tag2 = self._confirm_supervise()
                if sup2 == "SUSPEND":
                    self._pending_stage = "SUSPENDED"
                    self._pending_suspend_reason = tag2
                    if str(tag2) == "STARTUP_WARMUP":
                        confirm_resolved = False
                        logger.info(
                            "[%s_V5: CONFIRM_SUSPENDED_AT_DUE | %s progress=%d/%d",
                            self.coin, tag2,
                            int(getattr(self, "_pending_confirm_count", 0) or 0), int(max(need, 1)),
                        )
                        self._pending_upsert()
                        return (events, confirm_resolved)
                    self._pending_suspended_bars = int(getattr(self, "_pending_suspended_bars", 0) or 0) + 1
                    grace = self._suspend_grace_bars()
                    if self._pending_suspended_bars > grace:
                        self._last_open_block_reason = "EXPIRED(REGIME_CHANGED)"
                        logger.info("[%s_V5: ENTRY_REJECTED | Reason: %s", self.coin, self._last_open_block_reason)
                        self._clear_pending(stage="EXPIRED")
                    else:
                        logger.info(
                            "[%s_V5: CONFIRM_SUSPENDED_AT_DUE | %s %d/%d",
                            self.coin, tag2, int(self._pending_suspended_bars), int(grace),
                        )
                        confirm_resolved = False
                else:
                    self._last_open_block_reason = f"EXPIRED({tag2})"
                    logger.info("[%s_V5: ENTRY_REJECTED | Reason: %s", self.coin, self._last_open_block_reason)
                    self._clear_pending(stage="EXPIRED")
            self._pending_upsert()
        return (events, confirm_resolved)

    def _clear_pending(self, *, stage: str = "") -> None:
        # Drop in-memory confirm candidate. stage=EXPIRED keeps id for diagnostics.
        self._pending_signal_bar = -1
        self._pending_signal_side = None
        self._pending_omega = float("nan")
        self._pending_tier = ""
        self._pending_confirm_count = 0
        self._pending_suspended_bars = 0
        self._pending_suspend_reason = ""
        if stage:
            self._pending_stage = str(stage)
        else:
            self._pending_stage = ""
            self._pending_signal_id = ""
            self._pending_bar_ts_ms = 0
            self._pending_created_at = 0.0
            self._pending_expires_at = 0.0
            self._pending_required_confirm_bars = 0
            self._pending_portfolio_snapshot_version = ""
            self._pending_origin_engine = "MR"
            self._pending_entry_mode = "MR_EDGE"
            self._pending_entry_source = ""
            self._pending_impulse_switch_side = ""
        self._pending_sizing_source = ""
        self._pending_rs_fill = False

    def _make_pending_signal_id(self, side: Side) -> str:
        ts_ms = 0
        try:
            snap = self._htf.snapshot()
            raw = int(getattr(snap, "latest_completed_ts", 0) or getattr(snap, "last_3m_ts", 0) or 0)
            if raw > 0:
                if raw < 10**12:
                    raw *= 1000
                ts_ms = (raw // 14_400_000) * 14_400_000
        except Exception:
            ts_ms = 0
        if ts_ms <= 0:
            try:
                raw = int(float(getattr(self, "_cur_ts_ms", 0) or 0))
                if 0 < raw < 10**12:
                    raw *= 1000
                if raw >= 10**12:
                    ts_ms = (raw // 14_400_000) * 14_400_000
            except Exception:
                ts_ms = 0
        coin = str(self.coin or "").upper()
        sym = coin if coin.endswith("USDT") else f"{coin}USDT"
        sd = str(getattr(side, "value", side) or "?")
        mode = str(getattr(self, "_signal_entry_mode", "") or "MR_EDGE").upper().strip()
        strategy = "mr-resume-burst-v1" if mode == "MR_RESUME_BURST" else "mr-4h-edge-v5"
        return f"{sym}|MR|{ts_ms}|{sd}|{strategy}"

    def _arm_pending(self, signal: Side) -> None:
        # Arm a unique candidate. Same id already WAITING/CONFIRMED is not overwritten.
        try:
            from engine.orthogonal.runtime import last_portfolio_decision
            pd = last_portfolio_decision()
            eng = str(getattr(pd, "portfolio_engine", "") or "").upper() if pd is not None else ""
            raw = str(getattr(pd, "raw_regime", "") or "").upper() if pd is not None else ""
            if eng == "TREND" or raw.startswith("MAJOR_TREND"):
                return
        except Exception:
            pass
        sid = self._make_pending_signal_id(signal)
        source = (
            "P0_ALIGNED_MR"
            if bool(getattr(self, "_p0_aligned_mr", False))
            else str(getattr(self, "_signal_entry_mode", "") or "MR_EDGE").upper().strip()
        )
        side_s = str(getattr(signal, "value", signal) or "").upper()
        switch_side = ""
        try:
            from engine.live.impulse_switch_pause import (
                candidate_action,
                matching_switch_side,
                record_pause,
            )
            switch_side = matching_switch_side(source, side_s)
            action = candidate_action(source, side_s, switch_side)
            if action:
                try:
                    planned = float(getattr(self, "risk_pct", 0.0) or 0.0)
                except (TypeError, ValueError):
                    planned = None
                record_pause(
                    signal_id=sid,
                    symbol=str(getattr(self, "coin", "") or ""),
                    side=side_s,
                    entry_source=source,
                    switch_side=switch_side,
                    path="arm",
                    planned_risk_pct=planned,
                    state_dir=getattr(self, "_state_dir", None),
                    would_pause=(action == "would_pause"),
                )
            if action == "pause":
                return
        except Exception:
            switch_side = ""
        cur = str(getattr(self, "_pending_signal_id", "") or "")
        st = str(getattr(self, "_pending_stage", "") or "")
        if (
            cur
            and cur == sid
            and int(getattr(self, "_pending_signal_bar", -1)) >= 0
            and st in {"CREATED", "WAITING", "SUSPENDED", "CONFIRMED"}
        ):
            return
        self._pending_signal_bar = int(self._bar_idx)
        self._pending_signal_side = signal
        self._pending_tier = str(getattr(self, "signal_tier", "") or "")
        self._pending_signal_id = sid
        self._pending_stage = "CREATED"
        self._pending_origin_engine = "MR"
        self._pending_entry_mode = str(
            getattr(self, "_signal_entry_mode", "") or "MR_EDGE"
        ).upper().strip()
        self._pending_entry_source = source
        self._pending_impulse_switch_side = switch_side
        self._pending_sizing_source = ""
        self._pending_rs_fill = False
        self._pending_created_at = time.time()
        try:
            self._pending_required_confirm_bars = int(self._execution_confirm_bars())
        except Exception:
            self._pending_required_confirm_bars = int(self.confirm_bars or 1)
        need = max(1, int(getattr(self, "_pending_required_confirm_bars", 1) or 1))
        self._pending_expires_at = float(self._pending_created_at) + need * 180.0 + 8 * 180.0
        try:
            from engine.orthogonal.runtime import last_portfolio_decision
            pd = last_portfolio_decision()
            self._pending_portfolio_snapshot_version = str(getattr(pd, "state_version", "") or "") if pd is not None else ""
        except Exception:
            self._pending_portfolio_snapshot_version = ""
        try:
            self._pending_bar_ts_ms = int(getattr(self, "_cur_ts_ms", 0) or 0)
        except Exception:
            self._pending_bar_ts_ms = 0
        try:
            self._pending_omega = float(self._cur_omega)
        except (TypeError, ValueError):
            self._pending_omega = float("nan")
        # SUSPENDED_REGIME 状态机字段：进度从零起算，暂停期间不推进
        self._pending_confirm_count = 0
        self._pending_suspended_bars = 0
        self._pending_suspend_reason = ""
        try:
            self._pending_ref_price = float(self._cur_price)
        except (TypeError, ValueError):
            self._pending_ref_price = float("nan")
        try:
            self._pending_ref_atr = float(self._cur_atr)
        except (TypeError, ValueError):
            self._pending_ref_atr = float("nan")
        try:
            px = float(self._pending_ref_price)
            atr = float(self._pending_ref_atr)
            if px == px and atr == atr and px > 0 and atr > 0:
                self._pending_zone_low = px - atr
                self._pending_zone_high = px + atr
            else:
                self._pending_zone_low = 0.0
                self._pending_zone_high = 0.0
        except (TypeError, ValueError):
            self._pending_zone_low = 0.0
            self._pending_zone_high = 0.0
        self._pending_intent_id = ""
        self._pending_client_order_id = ""
        try:
            from engine.live.confirm_queue import upsert_from_trader
            upsert_from_trader(self)
        except Exception:
            pass

    def copy_pending_from(self, other: object) -> None:
        # Keep unique confirm candidate across strategy-path reload (remap bar index).
        if other is None:
            return
        pend = int(getattr(other, "_pending_signal_bar", -1))
        if pend < 0:
            return
        old_bar = int(getattr(other, "_bar_idx", -1) or -1)
        waited = max(0, old_bar - pend) if old_bar >= 0 else 0
        self._pending_signal_bar = max(0, int(self._bar_idx) - waited)
        self._pending_signal_side = getattr(other, "_pending_signal_side", None)
        try:
            self._pending_omega = float(getattr(other, "_pending_omega", float("nan")))
        except (TypeError, ValueError):
            self._pending_omega = float("nan")
        self._pending_tier = str(getattr(other, "_pending_tier", "") or "")
        self._pending_stage = str(getattr(other, "_pending_stage", "") or "WAITING")
        self._pending_signal_id = str(getattr(other, "_pending_signal_id", "") or "")
        self._pending_origin_engine = str(getattr(other, "_pending_origin_engine", "") or "MR")
        self._pending_entry_mode = str(
            getattr(other, "_pending_entry_mode", "") or "MR_EDGE"
        )
        self._pending_entry_source = str(getattr(other, "_pending_entry_source", "") or "")
        self._pending_impulse_switch_side = str(
            getattr(other, "_pending_impulse_switch_side", "") or ""
        )
        self._pending_sizing_source = str(getattr(other, "_pending_sizing_source", "") or "")
        self._pending_rs_fill = bool(getattr(other, "_pending_rs_fill", False))
        try:
            self._pending_created_at = float(getattr(other, "_pending_created_at", 0.0) or 0.0)
        except (TypeError, ValueError):
            self._pending_created_at = 0.0
        try:
            self._pending_required_confirm_bars = int(getattr(other, "_pending_required_confirm_bars", 0) or 0)
        except (TypeError, ValueError):
            self._pending_required_confirm_bars = 0
        try:
            self._pending_expires_at = float(getattr(other, "_pending_expires_at", 0.0) or 0.0)
        except (TypeError, ValueError):
            self._pending_expires_at = 0.0
        self._pending_portfolio_snapshot_version = str(getattr(other, "_pending_portfolio_snapshot_version", "") or "")
        try:
            self._pending_bar_ts_ms = int(getattr(other, "_pending_bar_ts_ms", 0) or 0)
        except Exception:
            self._pending_bar_ts_ms = 0
        # SUSPENDED_REGIME 字段随候选迁移；进度优先用源上的计数，缺省回退 waited
        try:
            self._pending_confirm_count = int(getattr(other, "_pending_confirm_count", waited) or waited)
        except (TypeError, ValueError):
            self._pending_confirm_count = int(waited)
        self._pending_suspended_bars = int(getattr(other, "_pending_suspended_bars", 0) or 0)
        self._pending_suspend_reason = str(getattr(other, "_pending_suspend_reason", "") or "")
        try:
            self._pending_ref_price = float(getattr(other, "_pending_ref_price", float("nan")))
        except (TypeError, ValueError):
            self._pending_ref_price = float("nan")
        try:
            self._pending_ref_atr = float(getattr(other, "_pending_ref_atr", float("nan")))
        except (TypeError, ValueError):
            self._pending_ref_atr = float("nan")

    def _router_enforce(self) -> bool:
        ov = getattr(self, "_router_enforce_override", None)
        if ov is not None:
            return bool(ov)
        try:
            from engine.regime_router import enforce_enabled
            return bool(enforce_enabled())
        except Exception:
            return False

    def _refresh_router_decision(self) -> None:
        hook = getattr(self, "_router_classify_hook", None)
        if not callable(hook):
            self._router_decision = None
            return
        try:
            self._router_decision = hook()
        except Exception:
            self._router_decision = None

    def _current_regime(self) -> str:
        d = getattr(self, "_router_decision", None)
        return str(getattr(d, "regime", "") or "")

    def _router_block_reason(self, world: str) -> str:
        d = getattr(self, "_router_decision", None)
        if d is None:
            return f"RegimeRouter_{world}_Denied(no_decision)"
        return f"RegimeRouter_{world}_Denied(regime={getattr(d, 'regime', 'NA')})"

    def _p0_portfolio_fail_closed(self, pd) -> bool:
        """UNKNOWN / BTC / coverage / warmup / bar-gap stay fail-closed."""
        try:
            from engine.orthogonal.constants import (
                PR_UNKNOWN,
                REASON_BAR_GAP_IN_REQUIRED_WINDOW,
                REASON_BREADTH_COVERAGE_INSUFFICIENT,
                REASON_BTC_DATA_UNKNOWN,
                REASON_INSUFFICIENT_COVERAGE,
                REASON_STARTUP_WARMUP_INCOMPLETE,
            )
        except Exception:
            return False
        pr = str(getattr(pd, "portfolio_regime", "") or "")
        reasons = tuple(str(x) for x in (getattr(pd, "reason_codes", ()) or ()))
        if pr == PR_UNKNOWN:
            return True
        p0 = {
            REASON_BTC_DATA_UNKNOWN,
            REASON_BAR_GAP_IN_REQUIRED_WINDOW,
            REASON_INSUFFICIENT_COVERAGE,
            REASON_BREADTH_COVERAGE_INSUFFICIENT,
            REASON_STARTUP_WARMUP_INCOMPLETE,
        }
        return any(r in p0 for r in reasons)

    def _market_data_blocks_new_signal(self) -> bool:
        """No new signal_id when bar_ts is stuck or market_data is STALE/UNKNOWN.

        Do not emit a fake signal for later gates. PortfolioEngine=NONE is
        already fail-closed via _p0_portfolio_fail_closed / btc_quality.
        """
        if not bool(getattr(self, "_bar_ts_advanced", True)):
            return True
        try:
            from engine.orthogonal.constants import (
                BTC_Q_READY,
                BTC_Q_STALE,
                BTC_Q_UNKNOWN,
                portfolio_enforce_enabled,
            )
            if not portfolio_enforce_enabled():
                return False
            from engine.orthogonal.runtime import last_portfolio_decision
            pd = last_portfolio_decision()
            if pd is not None and self._p0_portfolio_fail_closed(pd):
                return True
            from engine.orthogonal.btc_quality import get_btc_quality
            q = str(get_btc_quality().state.quality or "").upper()
            if q in {BTC_Q_STALE, BTC_Q_UNKNOWN}:
                return True
            if q and q != BTC_Q_READY:
                return True
        except Exception:
            return True
        return False

    def _mr_open_permitted(self) -> bool:
        d = getattr(self, "_router_decision", None)
        regime = str(getattr(d, "regime", "") or "").upper()
        try:
            from engine.orthogonal.constants import ENGINE_MR, ENGINE_TREND, portfolio_enforce_enabled
            from engine.orthogonal.runtime import last_portfolio_decision
            if portfolio_enforce_enabled():
                pd = last_portfolio_decision()
                if pd is None:
                    return False
                if self._p0_portfolio_fail_closed(pd):
                    return False
                pe = str(getattr(pd, "portfolio_engine", "") or "")
                # Portfolio MR is the book-wide world. Coin STRONG_* is
                # mr_block_active_cointrend (eligibility), not a book deny.
                # CONFIRMED must not bypass current PortfolioEngine=NONE.
                if pe == ENGINE_MR:
                    return True
                if pe == ENGINE_TREND:
                    return self._pending_is_with_portfolio_trend()
                return False
        except Exception:
            pass
        if not self._router_enforce():
            return True
        if d is None:
            return False
        return bool(getattr(d, "mr_allowed", False))

    def mr_entry_reserved(self) -> bool:
        """True if an MR position exists or a pending confirm will be allowed to open."""
        if self._position is not None:
            return True
        if int(getattr(self, "_pending_signal_bar", -1)) < 0:
            return False
        return self._mr_open_permitted()

    def _kappa_min_periods(self) -> int:
        try:
            default = "480" if str(os.environ.get("V5_STRATEGY_PARITY_MODE", "0") or "0").strip().lower() in {
                "1", "true", "yes", "y", "on",
            } else "120"
            n = int(float(os.environ.get("V5_KAPPA_MIN_PERIODS", default) or default))
        except (TypeError, ValueError):
            n = 480
        return max(20, min(n, int(self.kappa_window or 480)))

    def _effective_omega_high(self) -> float:
        """Coin omega_high, hard-capped by V5_OPEN_MAX_OMEGA. 900 means uncapped — treat as live max."""
        try:
            live_mx = float(os.environ.get("V5_OPEN_MAX_OMEGA", "25") or 25)
        except (TypeError, ValueError):
            live_mx = 25.0
        live_mx = max(0.0, live_mx)
        try:
            coin = float(self.omega_high or 0.0)
        except (TypeError, ValueError):
            coin = 0.0
        if coin <= 0.0 or coin >= 900.0:
            return live_mx if live_mx > 0.0 else 25.0
        if live_mx > 0.0:
            return min(coin, live_mx)
        return coin

    def _omega_for_entry(self) -> tuple[float, str]:
        """Range-gate omega at confirm: prefer live print, fall back to pending.

        Confirm-bar omega often dies to 0 or spikes to 20+; the print that
        opened pending is the signal. Spikes vs pending are still rejected.
        """
        cur = float(self._cur_omega) if self._cur_omega is not None else float("nan")
        try:
            pend = float(getattr(self, "_pending_omega", float("nan")))
        except (TypeError, ValueError):
            pend = float("nan")
        hi = self._effective_omega_high()
        lo = float(self.omega_low or 0.0)

        def _in_range(om: float) -> bool:
            if not math.isfinite(om) or om <= 0.0:
                return False
            if om <= lo:
                return False
            if hi > 0.0 and om >= hi:
                return False
            return True

        if math.isfinite(pend) and pend > 0.0 and math.isfinite(cur) and cur > 0.0:
            try:
                from engine.live.open_quality import check_omega_stability
                ok_s, s_reason = check_omega_stability(pend, cur)
                if not ok_s:
                    return cur, s_reason
            except Exception:
                pass
            if _in_range(cur):
                return cur, "current"
            if _in_range(pend):
                return pend, "pending"
            return cur, "current"
        if (not math.isfinite(cur) or cur <= 0.0) and _in_range(pend):
            return pend, "pending"
        return cur, "current"

    def _adaptive_drawdown_pct(self, current_roi: float) -> float:
        current_atr = self._tr_buf.mean
        if current_atr > 0 and self._atr_24h_mean > 0:
            relative_atr = current_atr / self._atr_24h_mean
        else:
            relative_atr = 1.0
        if relative_atr > self.volatility_high_threshold:
            drawdown_pct = 0.35
        elif relative_atr < self.volatility_low_threshold:
            drawdown_pct = 0.15
        else:
            drawdown_pct = 0.30
        if current_roi >= 3.0:
            drawdown_pct = 0.10
        return float(drawdown_pct)

    def _ladder_stage3_stop(self, *, ep: float, sd: float, side: Side, best_r: float, drawdown_pct: float) -> float:
        lock_r = float(best_r) * (1.0 - float(drawdown_pct))
        if side == Side.LONG:
            return float(ep) + lock_r * float(sd)
        return float(ep) - lock_r * float(sd)

    def _update_shadow_decision_chain(self, bar: Bar) -> None:
        """Optional shadow decision-chain hook (no-op unless V5_SHADOW_DC_ENABLE)."""
        if not self._shadow_dc_enabled or bar is None:
            return
        # Kept as an explicit hook so live warmup/reload paths stay compatible.
        return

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
        # Full window matches backtest (480). Before that, degrade to accumulated
        # samples so live reload / short history is not stuck on OmegaUnavailable.
        if self._amp_buf.ready_for(self._kappa_min_periods()) and self._vol_buf.total > 0:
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
        self._resume_vols.append(float(bar.volume or 0.0))
        cpx = float(bar.close)
        opx = float(bar.open)
        self._resume_up.append(True if cpx > opx else False if cpx < opx else None)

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

        # RVR 事件: entity > 4x 24H均值（与 backtest.precompute 一致）
        is_event = False
        if self._entity_buf.ready and self._entity_buf.mean > 0:
            try:
                rvr_mult = float(os.environ.get("V5_RVR_ENTITY_MULT", "4") or 4)
            except (TypeError, ValueError):
                rvr_mult = 4.0
            rvr_mult = max(2.0, rvr_mult)
            is_event = amp > self._entity_buf.mean * rvr_mult

        # 保存当前值
        self._cur_omega = omega
        self._cur_vol_ratio = vol_ratio
        self._cur_kappa_mom5 = kappa_mom5
        self._cur_h_max_4h = h_max_4h
        self._cur_l_min_4h = l_min_4h
        self._cur_is_event = is_event
        self._cur_atr = self._tr_buf.mean if self._tr_buf.ready else float("nan")
        adx_v, pdi_v, mdi_v = self._adx_tracker.update(bar.high, bar.low, bar.close)
        self._cur_adx = adx_v
        self._cur_pdi = pdi_v
        self._cur_mdi = mdi_v
        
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
        self._p0_aligned_mr = False
        self._alpha_override_adjusted = None
        self._signal_entry_mode = "MR_EDGE"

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
        hi = self._effective_omega_high()
        if hi > 0.0 and om >= hi:
            reason = f"Omega_Above_Threshold ({om:.2f} >= {hi:.2f})"
            if om > 25.0:
                reason = f"{reason} OMEGA_OUT_OF_DOMAIN"
            logger.info(f"[{self.coin}_V5: ENTRY_REJECTED | Reason: {reason}")
            return None

        # Signal tier upgrade by omega strength (S/A/B).
        # Default baseline is B; promote to A/S when omega is strong enough so
        # the regime gate (V5_FLAT_BLOCK_TIER_B) does not blanket-block quality
        # signals in RANGE markets.
        try:
            tier_s = float(os.environ.get("SIGNAL_TIER_S_OMEGA", "0") or 0)
            tier_a = float(os.environ.get("SIGNAL_TIER_A_OMEGA", "0") or 0)
        except Exception:
            tier_s = tier_a = 0.0
        if tier_s > 0 and om >= tier_s:
            self.signal_tier = "S"
        elif tier_a > 0 and om >= tier_a:
            self.signal_tier = "A"
        else:
            self.signal_tier = "B"

        # 缩量过滤。顺势收回且 3/15/30 量能一起爆发时，这一侧不走缩量门槛。
        vr = self._cur_vol_ratio
        vol_hot = math.isnan(vr) or vr >= self.vol_max
        resume = ""
        try:
            from engine.orthogonal.directional_guard import live_open_bias_side
            from engine.orthogonal.resume_burst import resume_side

            flags = list(self._resume_up)
            prev_up = flags[-2] if len(flags) >= 2 else None
            this_up = flags[-1] if flags else None
            resume = resume_side(live_open_bias_side(), prev_up, this_up, list(self._resume_vols))
        except Exception:
            resume = ""
        if vol_hot and not resume:
            reason = f"Volume_Ratio_Too_High ({vr:.2f} >= {self.vol_max})"
            logger.info(f"[{self.coin}_V5: ENTRY_REJECTED | Reason: {reason}")
            return None

        if self.use_adx_filter:
            ax = self._cur_adx
            pd_i = self._cur_pdi
            md_i = self._cur_mdi
            if math.isnan(ax) or math.isnan(pd_i) or math.isnan(md_i):
                reason = "ADX_Not_Ready"
                logger.info(f"[{self.coin}_V5: ENTRY_REJECTED | Reason: {reason}")
                return None
            if not (ax > self.adx_threshold):
                reason = f"ADX_Below_Threshold ({ax:.2f} <= {self.adx_threshold:.2f})"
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
        edge_thr = float(self.edge_thr)
        try:
            from engine.orthogonal.directional_guard import off_edge_threshold
            edge_thr = float(off_edge_threshold(edge_thr))
        except Exception:
            edge_thr = float(self.edge_thr)
        alert_high = c >= hm * (1.0 - edge_thr)  # 触碰上轨 → short
        alert_low = c <= lm * (1.0 + edge_thr)   # 触碰下轨 → long

        # A very narrow 4H range can overlap both edge bands. Branch order must
        # not invent a SHORT bias when the market evidence is ambiguous.
        if alert_high and alert_low:
            reason = "Ambiguous_Dual_Edge_Trigger"
            logger.info(f"[{self.coin}_V5: ENTRY_REJECTED | Reason: {reason}")
            return None

        if alert_high:
            if self.use_kappa_filter:
                km = self._cur_kappa_mom5
                if kappa_mom5_blocks(km, side="SHORT"):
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
            
            if vol_hot and resume != "SHORT":
                reason = f"Volume_Ratio_Too_High ({vr:.2f} >= {self.vol_max})"
                logger.info(f"[{self.coin}_V5: ENTRY_REJECTED | Reason: {reason}")
                return None
            if resume == "SHORT":
                self._signal_entry_mode = "MR_RESUME_BURST"
            return Side.SHORT
        
        elif alert_low:
            if self.use_kappa_filter:
                km = self._cur_kappa_mom5
                if kappa_mom5_blocks(km, side="LONG"):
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
            
            if vol_hot and resume != "LONG":
                reason = f"Volume_Ratio_Too_High ({vr:.2f} >= {self.vol_max})"
                logger.info(f"[{self.coin}_V5: ENTRY_REJECTED | Reason: {reason}")
                return None
            if resume == "LONG":
                self._signal_entry_mode = "MR_RESUME_BURST"
            return Side.LONG

        self._p0_aligned_mr = False
        aligned = ""
        try:
            from engine.orthogonal.directional_guard import try_aligned_mr_side
            aligned = try_aligned_mr_side(
                close=c,
                h4=hm,
                l4=lm,
                edge_thr=float(self.edge_thr),
                coin=str(self.coin or ""),
            )
        except Exception:
            aligned = ""
        if aligned in {"LONG", "SHORT"}:
            if self.use_kappa_filter:
                km = self._cur_kappa_mom5
                if kappa_mom5_blocks(km, side=aligned):
                    sign = "< 0" if aligned == "LONG" else "> 0"
                    reason = f"Kappa_Filter_Rejected (kappa_mom5={km:.6f} {sign})"
                    logger.info(f"[{self.coin}_V5: ENTRY_REJECTED | Reason: {reason}")
                    return None
            override_result = check_alpha_override(
                self.coin,
                aligned,
                self.edge_thr,
                self.risk_pct,
                target_omega=self._cur_omega,
                target_omega_mean=1.5,
            )
            if not override_result.get("allowed", True):
                reason = override_result["reason"]
                logger.warning(f"[{self.coin}_V5: ENTRY_BLOCKED | {reason}")
                return None
            if override_result.get("triggered"):
                self._alpha_override_adjusted = override_result
            self._p0_aligned_mr = True
            logger.info(
                "[%s_V5: P0_ALIGNED_MR %s | not at reverse 4H edge]",
                self.coin, aligned,
            )
            aligned_side = "LONG" if aligned == "LONG" else "SHORT"
            if vol_hot and resume != aligned_side:
                reason = f"Volume_Ratio_Too_High ({vr:.2f} >= {self.vol_max})"
                logger.info(f"[{self.coin}_V5: ENTRY_REJECTED | Reason: {reason}")
                return None
            return Side.LONG if aligned == "LONG" else Side.SHORT

        # 没有触碰边缘
        reason = "No_Edge_Trigger"
        logger.info(f"[{self.coin}_V5: ENTRY_REJECTED | Reason: {reason}")
        return None

    # ─────────────────────────────────────────
    # 开仓 (与回测 bt_v4 入场逻辑一致)
    # ─────────────────────────────────────────

    def _fail_try_open(self, stage: str, reason: str) -> None:
        self._last_try_open_stage = str(stage or "TRY_OPEN")
        self._last_open_block_reason = str(reason or stage or "TryOpenFailed")

    def _try_open(self, bar: Bar, side: Optional[Side] = None) -> Optional[TradeEvent]:
        """尝试开仓"""
        self._last_try_open_stage = ""
        if self._position is not None:
            self._fail_try_open("ALREADY_OPEN", "AlreadyHasPosition")
            return None

        time_since_flatten = time.time() - self._last_flatten_ts
        if self._force_flatten_pending or time_since_flatten < 10.0:
            if self._force_flatten_pending:
                logger.warning(f"[{self.coin}] Blocked: force_flatten pending")
                self._fail_try_open("FLATTEN_LOCK", "ForceFlattenPending")
            else:
                remaining = int(10.0 - time_since_flatten)
                logger.warning(f"[{self.coin}] Blocked: %ds cooldown since last flatten", remaining)
                self._fail_try_open("FLATTEN_COOLDOWN", f"FlattenCooldown({remaining}s)")
            return None

        if side is None:
            side = self._pending_signal_side
        if side is None:
            self._fail_try_open("NO_SIDE", "NoSide")
            return None

        om, om_src = self._omega_for_entry()
        if isinstance(om_src, str) and om_src.startswith("Omega"):
            self._last_open_block_reason = om_src
            logger.info(f"[{self.coin}_V5: ENTRY_REJECTED | Reason: {om_src}")
            return None
        if math.isnan(om) or om <= 0.0:
            self._last_open_block_reason = "OmegaUnavailable"
            logger.info(f"[{self.coin}_V5: ENTRY_REJECTED | Reason: Omega_Unavailable ({om})")
            return None
        if om <= self.omega_low:
            self._last_open_block_reason = f"Omega_Below_Threshold ({om:.2f} <= {self.omega_low})"
            logger.info(f"[{self.coin}_V5: ENTRY_REJECTED | Reason: {self._last_open_block_reason}")
            return None
        hi = self._effective_omega_high()
        if hi > 0.0 and om >= hi:
            self._last_open_block_reason = f"Omega_Above_Threshold ({om:.2f} >= {hi:.2f})"
            if om > 25.0:
                self._last_open_block_reason = f"{self._last_open_block_reason} OMEGA_OUT_OF_DOMAIN"
            logger.info(f"[{self.coin}_V5: ENTRY_REJECTED | Reason: {self._last_open_block_reason}")
            return None
        if om_src == "pending":
            logger.info(
                "[%s_V5: ENTRY_OMEGA_PENDING | pending=%.4f current=%s]",
                self.coin,
                float(om),
                f"{self._cur_omega:.4f}" if math.isfinite(float(self._cur_omega or float("nan"))) else "nan",
            )

        atr = self._cur_atr
        if math.isnan(atr):
            self._fail_try_open("ATR", "AtrUnavailable")
            return None

        ep_raw = bar.open  # 入场价取开盘价 (与回测一致)
        sd = atr * self.atr_sl
        if sd < 1e-12 or ep_raw < 1e-12:
            self._fail_try_open("SIZE", "StopDistanceOrEntryInvalid")
            return None

        # 冷却期检查
        if self._bar_idx <= self._last_exit_bar + self.cooldown:
            self._fail_try_open("COOLDOWN", "Cooldown_Period_Active")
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
        # 如果逻辑止损超过 60% 保证金亏损线，回缩到 60% 损位
        # ─────────────────────────────────────────
        # 正确逻辑: 用实际杠杆计算 (而非 risk_pct)
        # 价格变动 max_margin_loss_ratio / leverage = 60% 保证金亏损硬顶
        # 止损距离不应超过此价格变动, 否则等于等爆仓
        # 隐含杠杆 (回测一致性): risk_pct=5% -> 1/0.05=20x
        implied_leverage = 1.0 / self.risk_pct if self.risk_pct > 0 else 20.0
        if self.live_leverage > 0:
            # 实盘/Demo: 用实际杠杆计算止损钳制 (与真实爆仓线一致)。
            # 杠杆越低 -> max_loss_price_pct 越大 -> 止损距离越宽 -> 胜率越高。
            # 例如 lev=8x -> max_loss_pct=0.6/8=7.5% (合理), lev=30x -> 2% (太窄)。
            effective_leverage = self.live_leverage
            max_loss_price_pct = self.max_margin_loss_ratio / effective_leverage
        else:
            # live_leverage 尚未设置 (信号检查阶段早于 set_leverage)。
            # 用 env LEVERAGE 作为预期杠杆计算 (与 agent.py _phase_open 一致),
            # 避免用过高的 implied_leverage(20x) 导致信号阶段算出的止损与
            # 实际开仓后的止损不一致。
            _env_lev = float(os.environ.get("LEVERAGE", "8") or 8)
            max_loss_price_pct = self.max_margin_loss_ratio / max(_env_lev, 1.0)

        # Zero-Liq 止损距离 = ep * max_loss_price_pct (价格距离)
        max_loss_distance = abs(ep) * max_loss_price_pct
        # 转成 ATR 倍数 (用于和逻辑止损 sd 比较)
        max_loss_atr_ratio = max_loss_distance / atr if atr > 1e-12 else 999.0

        sl_clamped = False
        if side == Side.LONG:
            zero_liq_sl = ep - max_loss_distance
            if sl < zero_liq_sl:  # 逻辑止损太远(超过 60% 保证金线), 回缩
                sl = zero_liq_sl
                sl_clamped = True
                logger.info(f"[ZERO_LIQUIDATION_CALIBRATED] {self.coin} LONG: SL calibrated to 60% margin line at {sl:.4f} (lev={self.live_leverage}x, max_loss_pct={max_loss_price_pct:.4f})")
        else:
            zero_liq_sl = ep + max_loss_distance
            if sl > zero_liq_sl:  # 逻辑止损太远, 回缩
                sl = zero_liq_sl
                sl_clamped = True
                logger.info(f"[ZERO_LIQUIDATION_CALIBRATED] {self.coin} SHORT: SL calibrated to 60% margin line at {sl:.4f} (lev={self.live_leverage}x, max_loss_pct={max_loss_price_pct:.4f})")
        if sl_clamped:
            # Keep R unit = actual stop distance, not the pre-clamp ATR width.
            sd = max(abs(ep - sl), 1e-12)

        # 保存 Zero-Liquidation 止损价供交易所预挂
        zero_liq_sl_price = zero_liq_sl

        # 创建持仓 (清除 alpha override 状态，避免污染下次开仓)
        override_risk = self._alpha_override_adjusted["adjusted_risk"] if self._alpha_override_adjusted else self.risk_pct
        self._alpha_override_adjusted = None
        aligned_mr = bool(getattr(self, "_p0_aligned_mr", False))
        self._p0_aligned_mr = False
        src = str(getattr(self, "_pending_origin_engine", "") or "MR").upper().strip() or "MR"
        if src != "TREND" and self._pending_is_with_portfolio_trend():
            src = "TREND"
            self._pending_origin_engine = "TREND"
        pending_mode = str(
            getattr(self, "_pending_entry_mode", "") or "MR_EDGE"
        ).upper().strip()
        entry_mode = (
            "P0_ALIGNED_MR"
            if aligned_mr
            else ("TREND_HANDOVER" if src == "TREND" else pending_mode)
        )
        # The open discount is applied once at the final stop-risk cap.
        # Halving position_risk_pct here was applied again after the capital
        # layer rebuilt the ratio from quantity.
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
            engine_source=src,
            regime=self._current_regime(),
            entry_mode=entry_mode,
        )
        try:
            from engine.hermes_stoploss_audit import clear_stoploss_latch

            clear_stoploss_latch(coin=str(self.coin or ""), side=str(side.value))
        except Exception:
            pass
        try:
            from engine.orthogonal.runtime import stamp_open_lot
            stamp_open_lot(self, origin_engine=src, entry_mode=entry_mode, entry_direction=side.value)
        except Exception:
            if not getattr(self._position, "origin_engine", ""):
                self._position.origin_engine = src
                self._position.entry_mode_at_open = entry_mode
                self._position.entry_direction = side.value
        try:
            from engine.position_continuity.integrations import stamp_continuity_on_open

            stamp_continuity_on_open(
                self._position,
                symbol=self.coin,
                side=side.value,
                origin_engine=src,
                entry_price=ep,
                stop_price=sl,
                entry_regime=self._current_regime(),
            )
        except Exception:
            pass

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
            omega=round(om, 4) if not math.isnan(om) else 0.0,
            signal_tier=str(getattr(self, "signal_tier", "") or ""),
            vol_ratio=round(self._cur_vol_ratio, 4) if not math.isnan(self._cur_vol_ratio) else 0.0,
            kappa_mom5=round(self._cur_kappa_mom5, 6),
            zero_liquidation_sl=round(zero_liq_sl_price, 8),
            engine_source=src,
            regime=self._current_regime(),
            entry_mode=entry_mode,
            entry_source=str(getattr(self, "_pending_entry_source", "") or ""),
            impulse_switch_side=str(getattr(self, "_pending_impulse_switch_side", "") or ""),
            sizing_source=(
                "P0_ALIGNED_MR"
                if aligned_mr
                else (
                    str(getattr(self, "_pending_sizing_source", "") or "")
                    or ("TREND_HANDOVER" if src == "TREND" else "")
                )
            ),
            rs_fill=bool(getattr(self, "_pending_rs_fill", False)),
        )

    # ─────────────────────────────────────────
    # 持仓管理 (与回测 bt_v4 出场逻辑完全一致)
    # ─────────────────────────────────────────

    def _manage_position(self, bar: Bar) -> list[TradeEvent]:
        """管理活跃持仓: 止损/追踪止损/止盈/超时"""
        pos = self._position
        if pos is None:
            return []
        # ``_try_open`` / ``seed_trend_position`` create a tentative local
        # position before the exchange accepts the order.  It is not a real
        # position until ``confirm_open_filled`` runs.  Managing that tentative
        # object used to emit CLOSE_BTC_REVERSAL (and other exits) on the same
        # bar as OPEN; if the open was later rejected, live still processed the
        # close and produced a no-op "ghost close" in the ledger.
        if (
            str(getattr(self, "audit_source", "") or "").strip().lower() == "live"
            and not bool(getattr(pos, "confirmed", False))
        ):
            return []

        events: list[TradeEvent] = []
        sd = pos.risk_distance
        ep = pos.entry_price
        hold_bars = self._bar_idx - pos.entry_bar

        # Exchange/manual entries are protection-only custody. They must never
        # inherit strategy exits (BTC reversal, timeout, logic-kill, harvest,
        # Hermes, or tactical reductions) merely because the engine adopted
        # them. The operator owns the trade thesis; the engine owns only the
        # disaster stop and exchange reconciliation.
        if bool(getattr(pos, "manual_custody", False)):
            stop = float(getattr(pos, "stop_loss", 0.0) or 0.0)
            if stop > 0:
                hit = (pos.side == Side.LONG and bar.low <= stop) or (
                    pos.side == Side.SHORT and bar.high >= stop
                )
                if hit:
                    pr = self._pnl_r_at_stop(pos, stop)
                    self._push_close_event(
                        events, bar, EventType.CLOSE_STOP, stop, pr, hold_bars
                    )
            return events

        trend_evt = self._maybe_trend_native_exit(bar, pos, hold_bars)
        if trend_evt is not None:
            events.append(trend_evt)
            return events

        src_pos = str(getattr(pos, "engine_source", "") or "").upper().strip()
        if src_pos == "TREND":
            # TREND does not use MR ladder / trail / max_rr / max_hold.
            # Disaster hard-stop only (initial continuation SL).
            if pos.side == Side.LONG:
                if bar.low <= pos.stop_loss:
                    pr = self._pnl_r_at_stop(pos, pos.stop_loss)
                    self._push_close_event(events, bar, EventType.CLOSE_STOP, pos.stop_loss, pr, hold_bars)
            else:
                if bar.high >= pos.stop_loss:
                    pr = self._pnl_r_at_stop(pos, pos.stop_loss)
                    self._push_close_event(events, bar, EventType.CLOSE_STOP, pos.stop_loss, pr, hold_bars)
            return events
        
        # ─────────────────────────────────────────
        # Zero-Liquidation: 每秒检查保证金亏损
        # 如果保证金亏损达到 60%，立即市价平仓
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
            
            # 保证金亏损硬顶：8x 时代 30%≈3.75% 价距。动态 20/30x 后按杠杆回正，
            # 封顶仍是 max_margin_loss_ratio（默认 60%），避免 1% 噪声止损。
            hard_cap = float(self.max_margin_loss_ratio or 0.6)
            live_cap = effective_margin_exit_cap(
                leverage=float(self.live_leverage or 0.0),
                hard_cap=hard_cap,
            )
            exit_cap = live_cap if live_cap > 0 else hard_cap
            if self.live_leverage > 0:
                price_move = abs(bar.close - ep)
                max_move = exit_cap * ep / self.live_leverage
                margin_breached = price_move >= max_move and pnl_r < 0
            else:
                # fallback: 使用 risk_pct (仅回测/dry_run) — 回测不套 live cap，避免改 golden 期望
                margin_loss_threshold = hard_cap / self.risk_pct if self.risk_pct > 0 else 999
                margin_breached = pnl_r <= -margin_loss_threshold
            
            if margin_breached:
                close_price = bar.close
                pr = pnl_r - (ep * self.cost_per_side / sd)
                logger.warning(
                    f"[MARGIN_LOSS_CAP] {self.coin} margin loss >= {exit_cap*100:.0f}%, "
                    f"FORCE CLOSE at {close_price:.4f}, PnL_R={pnl_r:.4f}"
                )
                
                self._push_close_event(events, bar, EventType.CLOSE_STOP, close_price, pr, hold_bars)
                return events
        
        # ─────────────────────────────────────────
        # 超时平仓: 持仓超过 max_hold_bars 根K线，市价平仓
        # 顺势单不因超时提前离场，只跟硬止损 / BTC 反转。
        # ─────────────────────────────────────────
        if self.max_hold_bars > 0 and hold_bars >= self.max_hold_bars:
            side_s = "LONG" if pos.side == Side.LONG else "SHORT"
            if hold_with_trend(side_s):
                logger.info(
                    "[CLOSE_TIMEOUT] %s skip with-trend hold bars=%s max=%s",
                    self.coin, hold_bars, self.max_hold_bars,
                )
            else:
                close_price = bar.close
                if pos.side == Side.LONG:
                    pr = (close_price - ep) / sd
                else:
                    pr = (ep - close_price) / sd
                exit_cost_r = ep * pos.cost_per_side / sd
                pr -= exit_cost_r
                logger.warning(f"[CLOSE_TIMEOUT] {self.coin} held {hold_bars} bars >= max_hold={self.max_hold_bars}, FORCE CLOSE at {close_price:.4f}, R={pr:.4f}")
                self._push_close_event(events, bar, EventType.CLOSE_TIMEOUT, close_price, pr, hold_bars)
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
        
        # Ghost / 急反共用 BTC_SHOCK_REVERSAL 事实源，不再用 omega 贴 4h 边当方向。
        shock_snap = None
        has_shock_div = False
        try:
            from engine.btc_shock_reversal import (
                BtcShockReversalManager,
                LEVEL_CONFIRMED,
                LEVEL_EXTREME,
                REL_ADVERSE,
                is_reversal,
                position_exit_action,
                position_relation,
            )
            shock_snap = BtcShockReversalManager.get().snapshot()
            shock_rel = position_relation(
                "LONG" if pos.side == Side.LONG else "SHORT",
                shock_snap.shock_dir,
            )
            has_shock_div = bool(
                is_reversal(shock_snap.event)
                and shock_rel == REL_ADVERSE
                and shock_snap.level in {LEVEL_CONFIRMED, LEVEL_EXTREME}
            )
        except Exception:
            shock_snap = None
            has_shock_div = False
        if has_shock_div and self._bar_idx > pos.entry_bar + 3:
            exempt_om = ghost_guard_exempt_omega(8.0)
            action = ghost_guard_action(
                divergence_bars=int(pos.divergence_bars_count or 0) + 1,
                confirm_bars=int(self.divergence_confirm_bars or 3),
                current_r=current_r,
                omega=current_omega,
                exempt_omega=exempt_om,
            )
            if action == "none" and current_omega >= exempt_om:
                logger.info(f"[GHOST_GUARD] {self.coin} OMEGA_EXEMPT: omega={current_omega:.2f} >= {exempt_om:.2f}, keeping original logic")
                pos.divergence_detected = False
                pos.divergence_bars_count = 0
            else:
                pos.divergence_detected = True
                pos.divergence_bars_count += 1
                if action == "exit":
                    # 浮亏全平只走 BTC_SHOCK_REVERSAL EXTREME，Ghost 不再因标签对立杀仓。
                    logger.info(
                        f"[GHOST_GUARD] {self.coin} defer underwater exit to BTC_SHOCK_REVERSAL "
                        f"(bars={pos.divergence_bars_count} r={current_r:.4f})"
                    )
                if action == "tighten":
                        ultra_tight_step = 0.05
                        if pos.best_r >= ultra_tight_step:
                            if pos.side == Side.LONG:
                                new_tsl = ep + (pos.best_r - ultra_tight_step) * sd
                            else:
                                new_tsl = ep - (pos.best_r - ultra_tight_step) * sd
                            if self._append_trail_if_tighter(pos, new_tsl, bar, events):
                                logger.warning(f"[GHOST_GUARD] {self.coin} TIGHT_LOCK: divergence + positive_pnl={current_r:.4f}R, ultra tight stop at {new_tsl:.4f}")
        elif pos.divergence_detected:
            logger.info(f"[GHOST_GUARD] {self.coin} shock divergence resolved, resetting guard mode")
            pos.divergence_detected = False
            pos.divergence_bars_count = 0
        
# ───────────────────────────────────────────────────────────────────────
# BTC_SHOCK_REVERSAL：只处理「急反 + 仓位冲突」。标签对立不再全平。
        # ───────────────────────────────────────────────────────────────────────
        
        # 获取BTC趋势偏见（仅用于下方逆势保本收紧，不单独触发全平）
        trend_bias = BTCDirectionManager.get_trend_bias()
        
        reversal_action = "none"
        try:
            if shock_snap is not None and not pos.btc_reversal_reduced:
                reversal_action = position_exit_action(
                    side="LONG" if pos.side == Side.LONG else "SHORT",
                    current_r=current_r,
                    snap=shock_snap,
                )
                side_s = "LONG" if pos.side == Side.LONG else "SHORT"
                if reversal_action != "none" and hold_with_trend(side_s):
                    if not btc_reversal_confirmed_against(side_s):
                        reversal_action = "none"
        except Exception:
            reversal_action = "none"

        if reversal_action != "none" and not pos.btc_reversal_reduced:
            close_price = bar.close
            close_ratio = 1.0

            if reversal_action == "reduce_70":
                close_ratio = 0.7
                full_pr = current_r - (ep * pos.cost_per_side / sd) if sd > 0 else current_r
                pr, pos.remaining_ratio = apply_remaining_close(
                    getattr(pos, "remaining_ratio", 1.0), full_pr, close_ratio,
                )
                logger.warning(f"[BTC_SHOCK] {self.coin} 市场急反 EXTREME + ROI={current_r:.2f}>100%, CLOSE 70%")
                new_sl = ep + (current_r - 0.2) * sd if pos.side == Side.LONG else ep - (current_r - 0.2) * sd
                self._maybe_tighten_stop(pos, new_sl)

            elif reversal_action == "reduce_50":
                close_ratio = 0.5
                full_pr = current_r - (ep * pos.cost_per_side / sd) if sd > 0 else current_r
                pr, pos.remaining_ratio = apply_remaining_close(
                    getattr(pos, "remaining_ratio", 1.0), full_pr, close_ratio,
                )
                logger.warning(f"[BTC_SHOCK] {self.coin} 市场急反 EXTREME + 50%<ROI={current_r:.2f}<=100%, CLOSE 50%")
                self._maybe_tighten_stop(pos, ep)

            elif reversal_action == "tighten_be":
                logger.warning(f"[BTC_SHOCK] {self.coin} 市场急反 + ROI={current_r:.2f}>0%, SL 拉保本")
                self._maybe_tighten_stop(pos, ep)
                pos.btc_reversal_reduced = True
                return events

            elif reversal_action == "full_close":
                pr = current_r - (ep * pos.cost_per_side / sd) if sd > 0 else current_r
                logger.warning(f"[BTC_SHOCK] {self.coin} 市场急反 EXTREME + ROI={current_r:.2f}<=0%, FULL CLOSE")
                self._push_close_event(events, bar, EventType.CLOSE_BTC_REVERSAL, close_price, pr, hold_bars)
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
                if float(getattr(pos, "position_qty", 0.0) or 0.0) > 0:
                    # Scale by this event's close_ratio, not leftover remaining_ratio.
                    pos.position_qty = float(pos.position_qty) * (1.0 - float(close_ratio))
                return events

        if bool(getattr(pos, "_hermes_tp_adopt_block", False)):
            pos._hermes_tp_adopt_block = False
        # ───────────────────────────────────────────────────────────────────────
        # BTC_REVERSAL：中短周期方向换边并持续。CANDIDATE 不动；CONFIRMING 只挡新开。
        # ───────────────────────────────────────────────────────────────────────
        dir_action = "none"
        dir_snap = None
        try:
            from engine.btc_reversal import BtcReversalManager, position_exit_action as dir_exit_action
            dir_snap = BtcReversalManager.get().snapshot()
            if not pos.btc_dir_reversal_acted:
                side_s = "LONG" if pos.side == Side.LONG else "SHORT"
                bar_with = (
                    (side_s == "LONG" and float(bar.close) > float(bar.open))
                    or (side_s == "SHORT" and float(bar.close) < float(bar.open))
                )
                with_htf = False
                try:
                    from engine.orthogonal.directional_guard import live_open_bias_side
                    bias = live_open_bias_side()
                    with_htf = (bias == "UP" and side_s == "LONG") or (bias == "DOWN" and side_s == "SHORT")
                except Exception:
                    with_htf = False
                dir_action = dir_exit_action(
                    side=side_s,
                    current_r=current_r,
                    hold_bars=hold_bars,
                    snap=dir_snap,
                    bar_with_position=bar_with,
                    with_higher_tf=with_htf,
                )
        except Exception:
            dir_action = "none"
            dir_snap = None

        try:
            if dir_snap is not None:
                from engine.btc_reversal import position_relation as rev_relation, REL_ADVERSE
                from engine.engine_handover import mark_adverse_reversal, reversal_is_confirmed
                from engine.engine_handover import HandoverSnapshot
                ho = HandoverSnapshot(
                    facts_fresh=True,
                    rev_state=str(getattr(dir_snap, "state", "") or "NONE"),
                    rev_dir=str(getattr(dir_snap, "direction", "") or ""),
                )
                side_s = "LONG" if pos.side == Side.LONG else "SHORT"
                if reversal_is_confirmed(ho) and rev_relation(side_s, ho.rev_dir) == REL_ADVERSE:
                    mark_adverse_reversal(pos)
        except Exception:
            pass

        if dir_action != "none" and not pos.btc_dir_reversal_acted:
            close_price = bar.close
            close_ratio = 1.0
            if dir_action == "reduce_70":
                close_ratio = 0.7
                full_pr = current_r - (ep * pos.cost_per_side / sd) if sd > 0 else current_r
                pr, pos.remaining_ratio = apply_remaining_close(
                    getattr(pos, "remaining_ratio", 1.0), full_pr, close_ratio,
                )
                logger.warning(f"[BTC_REVERSAL] {self.coin} 方向反转 CONFIRMED + ROI={current_r:.2f}>100%, CLOSE 70%")
                new_sl = ep + (current_r - 0.2) * sd if pos.side == Side.LONG else ep - (current_r - 0.2) * sd
                self._maybe_tighten_stop(pos, new_sl)
            elif dir_action == "reduce_50":
                close_ratio = 0.5
                full_pr = current_r - (ep * pos.cost_per_side / sd) if sd > 0 else current_r
                pr, pos.remaining_ratio = apply_remaining_close(
                    getattr(pos, "remaining_ratio", 1.0), full_pr, close_ratio,
                )
                logger.warning(f"[BTC_REVERSAL] {self.coin} 方向反转 CONFIRMED + 50%<ROI={current_r:.2f}<=100%, CLOSE 50%")
                self._maybe_tighten_stop(pos, ep)
            elif dir_action == "tighten_be":
                logger.warning(f"[BTC_REVERSAL] {self.coin} 方向反转 CONFIRMED + ROI={current_r:.2f}>0%, SL 拉保本")
                self._maybe_tighten_stop(pos, ep)
                pos.btc_dir_reversal_acted = True
                return events
            elif dir_action == "full_close":
                pr = current_r - (ep * pos.cost_per_side / sd) if sd > 0 else current_r
                logger.warning(f"[BTC_REVERSAL] {self.coin} 方向反转 CONFIRMED + ROI={current_r:.2f}<=0%, FULL CLOSE")
                self._push_close_event(events, bar, EventType.CLOSE_BTC_DIR_REVERSAL, close_price, pr, hold_bars)
                return events
            if close_ratio < 1.0:
                events.append(TradeEvent(
                    event=EventType.REDUCE_BTC_DIR_REVERSAL,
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
                pos.btc_dir_reversal_acted = True
                if float(getattr(pos, "position_qty", 0.0) or 0.0) > 0:
                    pos.position_qty = float(pos.position_qty) * (1.0 - float(close_ratio))
                return events

        try:
            from engine.orthogonal.turn_close import apply_turn_close
            if apply_turn_close(self, pos, bar, current_r, hold_bars, events) == "closed":
                return events
        except Exception:
            logger.exception("[TURN_CLOSE] %s failed", self.coin)

        # [P0] 逆势单保本收紧：仅已盈利仓才拉到入场价。
        # 新开/浮亏仓若立刻把 SL 拽到 entry，下一 tick 穿过就变成 hold=1 / -1R。
        be_min_r = counter_trend_be_min_r()
        if current_r >= be_min_r:
            if trend_bias == "BULLISH" and pos.side == Side.SHORT:
                if self._maybe_tighten_stop(pos, pos.entry_price):
                    logger.warning("[COUNTER_TREND] %s SHORT in BULLISH trend, tightened to break-even: %.4f",
                                   self.coin, pos.stop_loss)
            elif trend_bias == "BEARISH" and pos.side == Side.LONG:
                if self._maybe_tighten_stop(pos, pos.entry_price):
                    logger.warning("[COUNTER_TREND] %s LONG in BEARISH trend, tightened to break-even: %.4f",
                                   self.coin, pos.stop_loss)
        
        # 1. 硬止损检查
        side_s = "LONG" if pos.side == Side.LONG else "SHORT"
        profit_lock = stop_is_profit_lock(
            side=side_s,
            entry=ep,
            stop=float(pos.stop_loss or 0.0),
            initial_stop=float(getattr(pos, "initial_stop_loss", 0.0) or 0.0),
        )
        skip_trail_hit = bool(hold_with_trend(side_s) and profit_lock)
        if pos.side == Side.LONG:
            if bar.low <= pos.stop_loss:
                if skip_trail_hit:
                    logger.info(
                        "[CLOSE_TRAIL] %s skip with-trend profit-lock sl=%.6f ep=%.6f — wait BTC reverse / hard stop",
                        self.coin, float(pos.stop_loss), ep,
                    )
                else:
                    pr = self._pnl_r_at_stop(pos, pos.stop_loss)
                    self._push_close_event(
                        events,
                        bar,
                        EventType.CLOSE_TRAIL if pos.best_r >= self.trail_step else EventType.CLOSE_STOP,
                        pos.stop_loss,
                        pr,
                        hold_bars,
                    )
                    return events
            cr = (bar.high - ep) / sd
        else:
            if bar.high >= pos.stop_loss:
                if skip_trail_hit:
                    logger.info(
                        "[CLOSE_TRAIL] %s skip with-trend profit-lock sl=%.6f ep=%.6f — wait BTC reverse / hard stop",
                        self.coin, float(pos.stop_loss), ep,
                    )
                else:
                    pr = self._pnl_r_at_stop(pos, pos.stop_loss)
                    self._push_close_event(
                        events,
                        bar,
                        EventType.CLOSE_TRAIL if pos.best_r >= self.trail_step else EventType.CLOSE_STOP,
                        pos.stop_loss,
                        pr,
                        hold_bars,
                    )
                    return events
            cr = (ep - bar.low) / sd

        # 2. Trailing stop 更新 - [8502-Elite] Lock-in Ladder
        if cr > pos.best_r:
            pos.best_r = cr
        
        # 计算当前 ROI (基于 risk_distance)
        current_roi = pos.best_r  # 已经是以 risk_distance 为单位的倍数
        drawdown_pct = self._adaptive_drawdown_pct(current_roi)
        if current_roi >= 3.0:
            logger.info("[Harvest_V2] %s ROI=%.2f >= 300%%, tightened drawdown to 10%%" % (self.coin, current_roi))
        
        # ───────────────────────────────────────────────────────────────────────
        # Stage 3: ROI ≥ stage3_roi → ladder drawdown trail (对齐 bt_v4)
        # 止损线 = ep ± best_r*(1-dd)*sd，不在本根用 high 算盈亏、close 成交。
        # 回撤平仓走下一根硬止损，PnL 用实际止损价。
        # ───────────────────────────────────────────────────────────────────────
        if current_roi >= self.stage3_roi:
            new_tsl = self._ladder_stage3_stop(
                ep=ep, sd=sd, side=pos.side, best_r=pos.best_r, drawdown_pct=drawdown_pct,
            )
            if self._append_trail_if_tighter(pos, new_tsl, bar, events):
                logger.info(f"[8502_STAGE3] {self.coin} ROI={current_roi:.2f}, drawdown_tolerance={drawdown_pct*100:.0f}%, stop={new_tsl:.4f}")
        
        # ───────────────────────────────────────────────────────────────────────
        # Stage 2: ROI ≥ 100% → 止损锁定在 50% 利润处
        # ───────────────────────────────────────────────────────────────────────
        elif current_roi >= self.stage2_roi:
            half_profit_price = ep + sd * 0.5 if pos.side == Side.LONG else ep - sd * 0.5
            new_tsl = half_profit_price
            if self._append_trail_if_tighter(pos, new_tsl, bar, events):
                logger.info(f"[8502_STAGE2] {self.coin} ROI={current_roi:.2f} >= 100%, locked profit at 50%: {new_tsl:.4f}")
        
        # ───────────────────────────────────────────────────────────────────────
        # Stage 1: ROI ≥ 50% → 止损移到开仓价 (Break-even)
        # ───────────────────────────────────────────────────────────────────────
        elif current_roi >= self.stage1_roi:
            new_tsl = ep
            if self._append_trail_if_tighter(pos, new_tsl, bar, events):
                logger.info(f"[8502_STAGE1] {self.coin} ROI={current_roi:.2f} >= 50%, moved stop to break-even {new_tsl:.4f}")
        
        # ───────────────────────────────────────────────────────────────────────
        # Stage 0: ROI < 50% → 正常追踪止损 (trail_step 步长)
        # ───────────────────────────────────────────────────────────────────────
        elif current_roi >= self.trail_step:
            # Use current bar R (cr), not Stage3-only current_r — that NameError
            # previously disabled dynamic trailing for the most common Stage0 band.
            new_tsl = ep + (cr - self.trail_step) * sd if pos.side == Side.LONG else ep - (cr - self.trail_step) * sd
            self._append_trail_if_tighter(pos, new_tsl, bar, events)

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
            harvest_ratio = 0.80
            pre_qty = float(getattr(pos, "position_qty", 0.0) or 0.0)
            pre_rem = float(getattr(pos, "remaining_ratio", 1.0) or 1.0)
            slice_r, rem = apply_remaining_close(
                pre_rem, pr, harvest_ratio,
            )
            pos.remaining_ratio = rem
            if float(getattr(pos, "position_qty", 0.0) or 0.0) > 0:
                pos.position_qty = float(pos.position_qty) * (1.0 - harvest_ratio)
            # 20% 仓位止损只收紧、不放松（可能已比 max_rr-1.0R 更紧）
            locked_stop_r = self.max_rr - 1.0
            if pos.side == Side.LONG:
                locked_stop_price = ep + locked_stop_r * sd
            else:
                locked_stop_price = ep - locked_stop_r * sd
            self._maybe_tighten_stop(pos, locked_stop_price)
            harvest_evt = TradeEvent(
                event=EventType.CLOSE_MAX_RR,
                coin=self.coin,
                timestamp=bar.timestamp,
                bar_index=self._bar_idx,
                side=pos.side,
                entry_price=round(pos.entry_price, 8),
                close_price=round(close_price, 8),
                pnl_r=round(slice_r, 4),
                hold_bars=hold_bars,
                best_r=round(pos.best_r, 4),
                stop_loss=round(pos.stop_loss, 8),
                risk_distance=round(pos.risk_distance, 8),
                close_ratio=float(harvest_ratio),
            )
            closed_qty = pre_qty * harvest_ratio if pre_qty > 0 else 0.0
            initial_qty = (pre_qty / pre_rem) if pre_rem > 0 and pre_qty > 0 else pre_qty
            life_id = ""
            try:
                from engine.live.hold_trail_skip import lifecycle_id_of

                life_id = lifecycle_id_of(pos)
            except Exception:
                life_id = ""
            reduce_req = "ex-" + uuid.uuid4().hex
            setattr(harvest_evt, "audit_exit_request_id", reduce_req)
            setattr(harvest_evt, "position_lifecycle_id", life_id)
            setattr(harvest_evt, "position_qty", closed_qty)
            setattr(harvest_evt, "initial_qty", initial_qty)
            if str(getattr(self, "audit_source", "replay") or "").strip().lower() == "live" and life_id:
                try:
                    exit_auditor.record_exit(
                        coin=self.coin,
                        side=str(pos.side.value) if hasattr(pos.side, "value") else "",
                        pnl_r=float(slice_r),
                        exit_reason="CLOSE_MAX_RR",
                        entry_price=float(pos.entry_price),
                        stop_loss=float(pos.stop_loss),
                        source="live",
                        verified=False,
                        position_lifecycle_id=life_id,
                        exit_request_id=reduce_req,
                        risk_distance=float(pos.risk_distance),
                        position_qty=closed_qty,
                        initial_qty=initial_qty,
                        remaining_ratio=pre_rem,
                    )
                except Exception:
                    pass
            events.append(harvest_evt)
            logger.warning("[Harvest_V2] %s ROI=%.2f >= %.1f, harvested 80%% at %.4f, R=%.4f" % (self.coin, pos.best_r, self.max_rr, close_price, slice_r))
            logger.warning("[Harvest_V2] %s 20%% position locked at %.4f (target max_rr - 1.0R = %.1fR)" % (self.coin, pos.stop_loss, locked_stop_r))

            pos._max_rr_harvested = True

            return events

        return events

    def _push_close_event(
        self,
        events: list,
        bar: Bar,
        event_type: EventType,
        close_price: float,
        pnl_r: float,
        hold_bars: int,
    ) -> Optional[TradeEvent]:
        evt = self._close_event(bar, event_type, close_price, pnl_r, hold_bars)
        if evt is not None:
            events.append(evt)
        return evt

    def _close_event(
        self, bar: Bar, event_type: EventType,
        close_price: float, pnl_r: float, hold_bars: int,
    ) -> Optional[TradeEvent]:
        """创建平仓事件并清理持仓。pnl_r 按剩余仓位缩放，避免减仓后再记整仓。"""
        pos = self._position
        continuity_audit_row: dict = {}
        try:
            from engine.position_continuity.integrations import shadow_audit_trader_close

            ok_close, why_close, continuity_audit_row = shadow_audit_trader_close(
                pos,
                event_type=event_type,
                requested_reason=str(event_type.value if hasattr(event_type, "value") else event_type),
                symbol=self.coin,
            )
            if not ok_close:
                logger.info(
                    "[%s] position_continuity shadow/enforce blocked close: %s",
                    self.coin,
                    why_close,
                )
                return None
        except Exception:
            pass
        rem = float(getattr(pos, "remaining_ratio", 1.0) or 1.0)
        rem = max(0.0, min(1.0, rem))
        pnl_r = float(pnl_r) * rem
        src = str(getattr(pos, "engine_source", "") or "") or "MR"
        reg = str(getattr(pos, "regime", "") or "") or self._current_regime()
        evt = TradeEvent(
            event=event_type,
            coin=self.coin,
            timestamp=bar.timestamp,
            bar_index=self._bar_idx,
            side=pos.side,
            entry_price=round(pos.entry_price, 8),
            close_price=round(close_price, 8),
            pnl_r=round(pnl_r, 4),
            close_ratio=1.0,
            hold_bars=hold_bars,
            best_r=round(pos.best_r, 4),
            stop_loss=round(pos.stop_loss, 8),
            risk_distance=round(pos.risk_distance, 8),
            engine_source=src,
            regime=reg,
        )
        setattr(
            evt,
            "continuity_exit_request_id",
            str(continuity_audit_row.get("exit_request_id") or ""),
        )
        setattr(evt, "continuity_would_deny", bool(continuity_audit_row.get("would_deny", False)))
        setattr(
            evt,
            "continuity_management_mode",
            str(continuity_audit_row.get("management_mode") or ""),
        )
        self._last_exit_bar = self._bar_idx
        # Record to audit + learning loop (APT-inspired)
        try:
            er = str(event_type.value if hasattr(event_type, "value") else event_type)
            src = str(getattr(self, "audit_source", "replay") or "replay").strip().lower()
            if src not in {"live", "replay"}:
                src = "replay"
            # live 平仓在交易所确认前只暂存（verified=False）：
            # 由 agent 在真实成交确认后 confirm_exit / 失败时 void_exit，
            # 防止失败平仓/幽灵仓位把虚构 pnl 写进审计与学习回路。
            live_unverified = src == "live"
            life_id = ""
            held_qty = float(getattr(pos, "position_qty", 0.0) or 0.0) if pos is not None else 0.0
            initial_qty = (held_qty / rem) if rem > 0 and held_qty > 0 else held_qty
            audit_req = "ex-" + uuid.uuid4().hex
            try:
                from engine.live.hold_trail_skip import lifecycle_id_of

                life_id = lifecycle_id_of(pos) if pos is not None else ""
            except Exception:
                life_id = ""
            exit_auditor.record_exit(
                coin=self.coin,
                side=str(pos.side.value) if pos and hasattr(pos.side, "value") else "",
                pnl_r=float(pnl_r),
                exit_reason=er,
                omega=float(self._cur_omega) if not math.isnan(self._cur_omega) else 0.0,
                hold_bars=int(hold_bars),
                entry_price=float(getattr(pos, "entry_price", 0.0) or 0.0) if pos is not None else 0.0,
                stop_loss=float(getattr(pos, "stop_loss", 0.0) or 0.0) if pos is not None else 0.0,
                source=src,
                verified=not live_unverified,
                position_lifecycle_id=life_id,
                exit_request_id=audit_req,
                risk_distance=float(getattr(pos, "risk_distance", 0.0) or 0.0) if pos is not None else 0.0,
                position_qty=held_qty,
                initial_qty=initial_qty,
                remaining_ratio=rem,
            )
            try:
                from engine.live.hold_trail_skip import lifecycle_id_of, note_hold_trail_exit

                note_hold_trail_exit(
                    self,
                    exit_reason=er,
                    pnl_r=float(pnl_r),
                    lifecycle_id=lifecycle_id_of(pos),
                )
            except Exception:
                pass
            if not live_unverified:
                learning_loop.on_trade_result(
                    coin=self.coin,
                    pnl_r=float(pnl_r),
                    exit_reason=er,
                    omega=float(self._cur_omega) if not math.isnan(self._cur_omega) else 0.0,
                    omega_low=float(self.omega_low),
                    edge_thr=float(self.edge_thr),
                    source=src,
                )
        except Exception:
            pass
        setattr(evt, "position_qty", float(getattr(pos, "position_qty", 0.0) or 0.0) if pos is not None else 0.0)
        setattr(evt, "position_lifecycle_id", str(locals().get("life_id", "") or ""))
        setattr(evt, "audit_exit_request_id", str(locals().get("audit_req", "") or ""))
        setattr(evt, "remaining_ratio", float(locals().get("rem", 1.0) or 0.0))
        setattr(evt, "initial_qty", float(locals().get("initial_qty", 0.0) or 0.0))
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
                "best_gain_pct": round(float(getattr(p, "best_gain_pct", 0.0) or 0.0), 4),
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
                "position_qty": round(float(getattr(p, "position_qty", 0.0) or 0.0), 8),
                "remaining_ratio": round(float(getattr(p, "remaining_ratio", 1.0) or 1.0), 6),
                "max_rr_harvested": bool(getattr(p, "_max_rr_harvested", False)),
                "entry_qty": round(float(getattr(p, "position_qty", 0.0) or 0.0), 8),
                "confirmed": bool(getattr(p, "confirmed", False)),
                "engine_source": str(getattr(p, "engine_source", "") or ""),
                "regime": str(getattr(p, "regime", "") or ""),
                "breakout_price": float(getattr(p, "breakout_price", 0.0) or 0.0),
                "entry_mode": str(getattr(p, "entry_mode", "") or ""),
                "origin_engine": str(getattr(p, "origin_engine", "") or getattr(p, "engine_source", "") or ""),
                "entry_mode_at_open": str(getattr(p, "entry_mode_at_open", "") or getattr(p, "entry_mode", "") or ""),
                "entry_direction": str(getattr(p, "entry_direction", "") or (p.side.value if getattr(p, "side", None) else "")),
                "permission_snapshot_id": str(getattr(p, "permission_snapshot_id", "") or ""),
                "portfolio_regime_at_open": str(getattr(p, "portfolio_regime_at_open", "") or ""),
                "confirmation_source_at_open": str(getattr(p, "confirmation_source_at_open", "") or ""),
                "strategy_version": str(getattr(p, "strategy_version", "") or ""),
                "opened_at": float(getattr(p, "opened_at", 0.0) or getattr(p, "entry_time", 0.0) or 0.0),
                "fast_transition_id": str(getattr(p, "fast_transition_id", "") or ""),
            }
        pend_side = self._pending_signal_side
        pending = None
        if int(getattr(self, "_pending_signal_bar", -1)) >= 0:
            pending = {
                "stage": str(getattr(self, "_pending_stage", "") or ""),
                "signal_id": str(getattr(self, "_pending_signal_id", "") or ""),
                "bar": int(self._pending_signal_bar),
                "side": str(getattr(pend_side, "value", pend_side) or ""),
                "tier": str(getattr(self, "_pending_tier", "") or ""),
                "omega": None if (not isinstance(self._pending_omega, (int, float)) or math.isnan(float(self._pending_omega))) else round(float(self._pending_omega), 6),
                "bar_ts_ms": int(getattr(self, "_pending_bar_ts_ms", 0) or 0),
                "need": int(self._execution_confirm_bars()),
                "waited": max(0, int(self._bar_idx) - int(self._pending_signal_bar)),
                "origin_engine": str(getattr(self, "_pending_origin_engine", "") or "MR"),
                "created_at": float(getattr(self, "_pending_created_at", 0.0) or 0.0),
                "expires_at": float(getattr(self, "_pending_expires_at", 0.0) or 0.0),
                "portfolio_snapshot_version": str(getattr(self, "_pending_portfolio_snapshot_version", "") or ""),
            }
        return {
            "coin": self.coin,
            "bar_index": self._bar_idx,
            "position": pos_dict,
            "pending": pending,
            "last_exit_bar": self._last_exit_bar,
            "indicators": {
                "omega": round(self._cur_omega, 4) if not math.isnan(self._cur_omega) else None,
                "vol_ratio": round(self._cur_vol_ratio, 4) if not math.isnan(self._cur_vol_ratio) else None,
                "kappa_mom5": round(self._cur_kappa_mom5, 6),
                "atr": round(self._cur_atr, 8) if not math.isnan(self._cur_atr) else None,
            },
            "max_margin_loss_ratio": self.max_margin_loss_ratio,
        }

    def confirm_open_filled(
        self,
        *,
        entry_time: float = 0.0,
        quantity: float = 0.0,
        entry_price: float = 0.0,
        stop_loss: float = 0.0,
    ) -> None:
        """确认开仓已成交 (backtest parity 兼容)"""
        pos = self._position
        if pos is None:
            return
        pos.position_qty = float(quantity or 0.0)
        pos.confirmed = True
        coid = str(getattr(self, "_pending_client_order_id", "") or "").strip()
        if coid:
            try:
                from engine.live.hold_trail_skip import rebind_lifecycle

                rebind_lifecycle(self, pos, coid)
            except Exception:
                if not str(getattr(pos, "position_lifecycle_id", "") or "").strip():
                    pos.position_lifecycle_id = coid
        if entry_time and entry_time > 0:
            pos.entry_time = float(entry_time)
        try:
            ep = float(entry_price or 0.0)
            if ep > 0:
                pos.entry_price = ep
                pos.entry_price_raw = ep
            sl = float(stop_loss or 0.0)
            if sl > 0:
                pos.stop_loss = sl
                pos.risk_distance = abs(float(pos.entry_price or 0.0) - sl)
                setattr(pos, "initial_stop_loss", sl)
        except Exception:
            pass
        try:
            from engine.live.confirm_queue import mark_consumed
            mark_consumed(
                str(getattr(self, "_pending_signal_id", "") or ""),
                reason="FILLED",
                client_order_id=str(getattr(self, "_pending_client_order_id", "") or ""),
            )
        except Exception:
            pass
        self._clear_pending()

    def set_actual_leverage(self, leverage: int) -> None:
        """设置实际交易所杠杆 (供 Zero-Liquidation 60%保证金止损使用)"""
        try:
            self.live_leverage = int(leverage or 0)
        except Exception:
            self.live_leverage = 0

    def apply_adopted_best_gain(
        self,
        *,
        kline_price_frac: float = 0.0,
        persisted_best_gain_pct: float = 0.0,
        mark_price: float = 0.0,
    ) -> float:
        """Keep the highest margin-ROI peak across mark / persisted / kline reconstruct.

        Restart adopt used to store a price fraction (0.04) or persisted/100, which
        made Hermes treat a 53% peak as ~0 and restart tracking from the live mark.
        """
        pos = self._position
        if pos is None:
            return 0.0
        lev = float(self.live_leverage or 0.0)
        if lev <= 0:
            lev = 1.0
        cur = 0.0
        mp = float(mark_price or 0.0)
        if mp > 0:
            cur = max(0.0, self._margin_roi_pct(mark_price=mp))
        persisted = float(persisted_best_gain_pct or 0.0)
        if 0.0 < persisted < 1.0:
            persisted_roi = persisted * lev * 100.0
        else:
            persisted_roi = max(0.0, persisted)
        kline_roi = max(0.0, float(kline_price_frac or 0.0)) * lev * 100.0
        pos.best_gain_pct = max(
            float(pos.best_gain_pct or 0.0),
            cur,
            persisted_roi,
            kline_roi,
        )
        return float(pos.best_gain_pct)

    def get_current_max_loss_pct(self, leverage: float | None = None) -> float:
        """保证金最大亏损比例 (默认 60%)。"""
        return float(self.max_margin_loss_ratio)

    def get_dynamic_stop_limit(
        self,
        entry_price: float,
        side: Side,
        leverage: float | None = None,
    ) -> float:
        """按杠杆回推的 60% 保证金止损价；无杠杆时退回 ATR 止损距离。"""
        ep = float(entry_price or 0.0)
        if ep <= 0:
            return 0.0
        lev = float(leverage if leverage is not None else (self.live_leverage or 0) or 0.0)
        if lev > 0:
            max_move = float(self.max_margin_loss_ratio) * ep / lev
            return (ep - max_move) if side == Side.LONG else (ep + max_move)
        atr = float(self._cur_atr) if not math.isnan(float(self._cur_atr or float("nan"))) else 0.0
        sd = (atr * float(self.atr_sl)) if atr > 0 else (ep * 0.002)
        return (ep - sd) if side == Side.LONG else (ep + sd)

    def calibrate_stop_loss(
        self,
        entry_price: float,
        side: Side,
        stop_loss: float,
        leverage: float | None = None,
    ) -> tuple[float, float, float, bool]:
        """将逻辑止损收紧到 60% 保证金线以内。

        Returns: (stop_loss, risk_distance, max_margin_loss_ratio, calibrated)
        """
        ep = float(entry_price or 0.0)
        sl = float(stop_loss or 0.0)
        if ep <= 0 or sl <= 0:
            return sl, max(abs(ep - sl), 0.0), float(self.max_margin_loss_ratio), False
        lev = float(leverage if leverage is not None else (self.live_leverage or 0) or 0.0)
        calibrated = False
        if lev > 0:
            max_move = float(self.max_margin_loss_ratio) * ep / lev
            zsl = (ep - max_move) if side == Side.LONG else (ep + max_move)
            if side == Side.LONG and sl < zsl:
                sl = float(zsl)
                calibrated = True
            elif side == Side.SHORT and sl > zsl:
                sl = float(zsl)
                calibrated = True
        return sl, abs(ep - sl), float(self.max_margin_loss_ratio), calibrated

    def adopt_exchange_position(
        self,
        *,
        side: Side,
        entry_price: float,
        quantity: float,
        leverage: int = 0,
        entry_time: float = 0.0,
        mark_price: float | None = None,
        stop_loss: float | None = None,
        provenance: dict | None = None,
    ) -> None:
        """接管交易所已有持仓，恢复本地管理（重启后系统仓位，非真正孤儿）。"""
        ep = float(entry_price or 0.0)
        qty = float(quantity or 0.0)
        if ep <= 0 or qty <= 0:
            return
        if int(leverage or 0) > 0:
            self.set_actual_leverage(int(leverage))
        atr = float(self._cur_atr) if not math.isnan(float(self._cur_atr or float("nan"))) else 0.0
        sd = (atr * float(self.atr_sl)) if atr > 0 else max(ep * 0.002, 1e-8)
        if stop_loss is not None and float(stop_loss) > 0:
            sl = float(stop_loss)
            sd = max(abs(ep - sl), 1e-8)
        else:
            sl = (ep - sd) if side == Side.LONG else (ep + sd)
            sl, sd, _, _ = self.calibrate_stop_loss(ep, side, sl, leverage=float(self.live_leverage or 0))
        best_r = 0.0
        best_gain_pct = 0.0
        try:
            mp = float(mark_price or 0.0)
        except Exception:
            mp = 0.0
        if mp > 0 and sd > 1e-12:
            if side == Side.LONG:
                best_r = max(0.0, (mp - ep) / sd)
                best_gain_pct = max(0.0, (mp - ep) / ep * 100.0 * float(self.live_leverage or 1))
            else:
                best_r = max(0.0, (ep - mp) / sd)
                best_gain_pct = max(0.0, (ep - mp) / ep * 100.0 * float(self.live_leverage or 1))
        self._position = OpenPosition(
            side=side,
            entry_bar=int(self._bar_idx or 0),
            entry_price=ep,
            entry_price_raw=ep,
            stop_loss=float(sl),
            risk_distance=float(sd),
            best_r=float(best_r),
            best_gain_pct=float(best_gain_pct),
            position_qty=qty,
            cost_per_side=float(self.cost_per_side or 0.0),
            entry_time=float(entry_time or time.time()),
            confirmed=True,
        )
        try:
            from engine.orthogonal.runtime import restore_adopted_lot
            restore_adopted_lot(self, tags=provenance)
        except Exception:
            if provenance:
                for k, v in (provenance or {}).items():
                    if hasattr(self._position, k) and v not in (None, ""):
                        try:
                            setattr(self._position, k, v)
                        except Exception:
                            pass
            elif not getattr(self._position, "origin_engine", ""):
                self._position.origin_engine = "LEGACY_UNKNOWN"
        self._clear_pending()
        self._force_flatten_pending = False
        try:
            from engine.hermes_stoploss_audit import restore_stoploss_last_step

            side_s = "LONG" if side == Side.LONG else "SHORT"
            restored = float(
                restore_stoploss_last_step(
                    coin=str(self.coin or ""),
                    side=side_s,
                    entry_time=float(entry_time or 0.0),
                )
                or 0.0
            )
            setattr(self._position, "_adopted_boot", True)
            setattr(self._position, "_hermes_tp_adopt_block", True)
            setattr(self._position, "_hermes_sl_last_step", restored)
        except Exception:
            try:
                setattr(self._position, "_adopted_boot", True)
                setattr(self._position, "_hermes_tp_adopt_block", True)
            except Exception:
                pass

    def _margin_roi_pct(self, *, mark_price: float) -> float:
        pos = self._position
        if pos is None:
            return 0.0
        ep = float(pos.entry_price or 0.0)
        mp = float(mark_price or 0.0)
        if ep <= 0 or mp <= 0:
            return 0.0
        lev = float(self.live_leverage or 0.0)
        if lev <= 0:
            lev = 1.0
        if pos.side == Side.LONG:
            return (mp - ep) / ep * 100.0 * lev
        return (ep - mp) / ep * 100.0 * lev

    def _stop_from_margin_roi(self, *, locked_roi_pct: float) -> float:
        """Convert locked margin-ROI% into a stop price (never loosens later)."""
        pos = self._position
        if pos is None:
            return 0.0
        ep = float(pos.entry_price or 0.0)
        if ep <= 0:
            return 0.0
        lev = float(self.live_leverage or 0.0)
        if lev <= 0:
            lev = 1.0
        price_move_pct = float(locked_roi_pct) / lev / 100.0
        if pos.side == Side.LONG:
            return ep * (1.0 + price_move_pct)
        return ep * (1.0 - price_move_pct)

    def _maybe_tighten_stop(self, pos: OpenPosition | None, new_tsl: float) -> bool:
        """Move SL only when the new price is strictly tighter. Never loosen."""
        if pos is None:
            return False
        try:
            target = float(new_tsl or 0.0)
        except (TypeError, ValueError):
            return False
        if target <= 0:
            return False
        cur = float(getattr(pos, "stop_loss", 0.0) or 0.0)
        if pos.side == Side.LONG:
            tighter = target > cur
        else:
            tighter = cur <= 0 or target < cur
        if not tighter:
            return False
        pos.stop_loss = target
        return True

    def _append_trail_if_tighter(
        self,
        pos: OpenPosition | None,
        new_tsl: float,
        bar: Bar,
        events: list,
    ) -> bool:
        if pos is None:
            return False
        side_s = "LONG" if pos.side == Side.LONG else "SHORT"
        if hold_with_trend(side_s):
            try:
                from engine.live.hold_trail_skip import note_dynamic_trail_skip

                note_dynamic_trail_skip(self, reason="kline_dynamic_trail")
            except Exception:
                pass
            return False
        if not self._maybe_tighten_stop(pos, new_tsl):
            return False
        events.append(TradeEvent(
            event=EventType.TRAIL_UPDATE,
            coin=self.coin,
            timestamp=str(getattr(bar, "timestamp", "") or ""),
            bar_index=int(self._bar_idx),
            side=pos.side,
            new_trail_stop=round(float(pos.stop_loss), 8),
            best_r=round(float(pos.best_r or 0.0), 4),
        ))
        return True

    def _trail_update_event(
        self,
        *,
        new_tsl: float,
        timestamp: str,
        bar_index: int,
        instruction_source: str = "strategy",
    ) -> TradeEvent | None:
        pos = self._position
        if pos is None or new_tsl <= 0:
            return None
        if not self._maybe_tighten_stop(pos, float(new_tsl)):
            return None
        evt = TradeEvent(
            event=EventType.TRAIL_UPDATE,
            coin=self.coin,
            timestamp=str(timestamp),
            bar_index=int(bar_index),
            side=pos.side,
            new_trail_stop=round(float(new_tsl), 8),
            best_r=round(float(pos.best_r or 0.0), 4),
        )
        try:
            setattr(evt, "instruction_source", str(instruction_source or "strategy"))
        except Exception:
            pass
        return evt

    def maybe_dynamic_trail_by_mark(self, *, mark_price: float, now_ts: float = 0.0) -> list[TradeEvent]:
        """Intra-bar dynamic trailing using mark price (complements 3m on_bar ladder)."""
        pos = self._position
        if pos is None or not bool(getattr(pos, "confirmed", False)):
            return []
        # TREND / FAST_PROBE keep the initial disaster SL. Mark-trail is MR ladder.
        if str(getattr(pos, "engine_source", "") or "").upper().strip() == "TREND":
            return []
        side_s = "LONG" if pos.side == Side.LONG else "SHORT"
        if hold_with_trend(side_s):
            try:
                from engine.live.hold_trail_skip import note_dynamic_trail_skip

                note_dynamic_trail_skip(
                    self,
                    reason="mark_dynamic_trail",
                    mark_price=float(mark_price or 0.0),
                    now=float(now_ts) if now_ts else None,
                )
            except Exception:
                pass
            return []
        mp = float(mark_price or 0.0)
        ep = float(pos.entry_price or 0.0)
        sd = float(pos.risk_distance or 0.0)
        if mp <= 0 or ep <= 0 or sd <= 1e-12:
            return []
        ts = float(now_ts or time.time())
        # Pace exchange TRAIL updates (heartbeat is ~10s).
        if (ts - float(self._last_mark_trail_ts or 0.0)) < 15.0:
            return []
        if pos.side == Side.LONG:
            cr = (mp - ep) / sd
        else:
            cr = (ep - mp) / sd
        if cr > float(pos.best_r or 0.0):
            pos.best_r = float(cr)
        current_roi = float(pos.best_r or 0.0)
        events: list[TradeEvent] = []
        ts_s = str(int(ts * 1000))
        bar_i = int(self._bar_idx or 0)
        new_tsl = 0.0
        if current_roi >= float(self.stage3_roi):
            dd = self._adaptive_drawdown_pct(current_roi)
            new_tsl = self._ladder_stage3_stop(
                ep=ep, sd=sd, side=pos.side, best_r=float(pos.best_r or 0.0), drawdown_pct=dd,
            )
        elif current_roi >= float(self.stage2_roi):
            new_tsl = ep + sd * 0.5 if pos.side == Side.LONG else ep - sd * 0.5
        elif current_roi >= float(self.stage1_roi):
            new_tsl = ep
        elif current_roi >= float(self.trail_step):
            new_tsl = ep + (cr - self.trail_step) * sd if pos.side == Side.LONG else ep - (cr - self.trail_step) * sd
        evt = self._trail_update_event(
            new_tsl=float(new_tsl),
            timestamp=ts_s,
            bar_index=bar_i,
            instruction_source="mark_trail",
        )
        if evt is not None:
            self._last_mark_trail_ts = ts
            events.append(evt)
            logger.info(
                "[MARK_TRAIL] %s best_r=%.2f cr=%.2f new_stop=%.6f",
                self.coin,
                float(pos.best_r or 0.0),
                float(cr),
                float(evt.new_trail_stop),
            )
        return events

    def maybe_profit_protect_by_mark(self, *, mark_price: float, now_ts: float = 0.0) -> list[TradeEvent]:
        """Mark-price gear-lock profit protect (exit_rules.profit_protect)."""
        pos = self._position
        if pos is None or not bool(getattr(pos, "confirmed", False)):
            return []
        cfg = self.profit_protect if isinstance(self.profit_protect, dict) else {}
        if not cfg:
            return []
        mode = str(cfg.get("mode") or "gear_lock_profit").strip().lower()
        if mode not in {"gear_lock_profit", "gear_lock", "1", "true", "on"}:
            return []
        mp = float(mark_price or 0.0)
        if mp <= 0:
            return []
        gain = self._margin_roi_pct(mark_price=mp)
        if gain > float(pos.best_gain_pct or 0.0):
            pos.best_gain_pct = float(gain)
        best = float(pos.best_gain_pct or 0.0)
        try:
            start_lock = float(cfg.get("start_lock_gain_pct", 30.0) or 30.0)
            iso_gain = float(cfg.get("iso_gain_pct", 18.0) or 18.0)
            step_gain = float(cfg.get("step_gain_pct", 7.0) or 7.0)
            step_lock = float(cfg.get("step_lock_pct", 20.0) or 20.0)
            min_start = float(os.environ.get("V5_GEAR_LOCK_MIN_START_PCT", "0") or 0)
        except Exception:
            return []
        if min_start > 0:
            start_lock = max(start_lock, min_start)
        if best < start_lock:
            return []
        # Discrete gears above start_lock; each step raises locked margin-ROI.
        steps = 0
        if step_gain > 1e-9:
            steps = int(max(0.0, best - start_lock) // step_gain)
        # step_lock_pct interpreted as % of step_gain added to the lock floor
        locked = iso_gain + float(steps) * step_gain * (step_lock / 100.0)
        locked = max(iso_gain, min(locked, best))
        new_tsl = self._stop_from_margin_roi(locked_roi_pct=locked)
        ts = float(now_ts or time.time())
        evt = self._trail_update_event(
            new_tsl=float(new_tsl),
            timestamp=str(int(ts * 1000)),
            bar_index=int(self._bar_idx or 0),
            instruction_source="profit_protect",
        )
        if evt is None:
            return []
        logger.info(
            "[PROFIT_PROTECT] %s mode=%s best_roi=%.2f%% locked=%.2f%% stop=%.6f",
            self.coin,
            mode,
            best,
            locked,
            float(evt.new_trail_stop),
        )
        return [evt]

    def _hermes_indicators_trusted(self) -> bool:
        try:
            omega = float(self._cur_omega)
        except Exception:
            return False
        if math.isnan(omega):
            return False
        amp_ready = bool(getattr(getattr(self, "_amp_buf", None), "ready", False))
        if not amp_ready:
            return False
        if bool(getattr(self, "_history_from_parquet", False)):
            if int(getattr(self, "_live_closed_bars", 0) or 0) < 1:
                return False
        return True

    def _hermes_adopt_exit_blocked(self, pos: Any) -> bool:
        if pos is None or not bool(getattr(pos, "_adopted_boot", False)):
            return False
        return int(getattr(self, "_live_closed_bars", 0) or 0) < 1

    def _hermes_snapshot_extra(self) -> dict:
        btc = str(getattr(self, "_btc_direction_cache", "") or "FLAT").upper()
        if btc in {"NONE", ""}:
            btc = "FLAT"
        pos = getattr(self, "_position", None)
        return {
            "btc_trend_bias": btc,
            "symbol_bias": "FLAT",
            "omega": float(self._cur_omega) if not math.isnan(float(self._cur_omega or 0.0)) else 0.0,
            "vol_ratio": float(self._cur_vol_ratio) if not math.isnan(float(self._cur_vol_ratio or 0.0)) else 0.0,
            "indicators_trusted": bool(self._hermes_indicators_trusted()),
            "adopt_exit_blocked": bool(self._hermes_adopt_exit_blocked(pos)),
        }

    def maybe_hermes_stoploss_audit_by_mark(self, *, mark_price: float, now_ts: float = 0.0) -> list[TradeEvent]:
        """Hermes SL: audit from 10% loss; hard EXIT at 40%; force EXIT at 60%."""
        pos = self._position
        if pos is None or not bool(getattr(pos, "confirmed", False)):
            return []
        if bool(getattr(pos, "manual_custody", False)):
            return []
        mp = float(mark_price or 0.0)
        ep = float(pos.entry_price or 0.0)
        lev = float(self.live_leverage or 0.0)
        if mp <= 0 or ep <= 0 or lev <= 0:
            return []
        try:
            from engine.hermes_stoploss_audit import maybe_stoploss_audit
        except Exception:
            return []
        side = "LONG" if pos.side == Side.LONG else "SHORT"
        # Only audit when currently in loss vs entry.
        if pos.side == Side.LONG and mp >= ep:
            return []
        if pos.side == Side.SHORT and mp <= ep:
            return []
        pos_id = str(getattr(pos, "position_lifecycle_id", "") or getattr(pos, "entry_time", "") or self.coin)
        init_sl = float(getattr(pos, "initial_stop_loss", 0.0) or 0.0)
        if init_sl <= 0:
            init_sl = float(pos.stop_loss or 0.0)
            try:
                setattr(pos, "initial_stop_loss", float(init_sl))
            except Exception:
                pass
        ts = float(now_ts or time.time())
        decision = maybe_stoploss_audit(
            coin=self.coin,
            side=side,
            pos_id=pos_id,
            entry_price=ep,
            mark_price=mp,
            stop_loss=float(pos.stop_loss or 0.0),
            initial_stop_loss=float(init_sl),
            best_r=float(pos.best_r or 0.0),
            best_gain_pct=float(pos.best_gain_pct or 0.0),
            hold_bars=int(max(0, int(self._bar_idx or 0) - int(pos.entry_bar or 0))),
            bar_ts_ms=int(ts * 1000),
            now_ts=ts,
            leverage=lev,
            last_step_pct=float(getattr(pos, "_hermes_sl_last_step", 0.0) or 0.0),
            last_audit_ts=float(getattr(pos, "_hermes_sl_last_ts", 0.0) or 0.0),
            policy_llm_enabled=str(os.environ.get("V5_HERMES_STOPLOSS_USE_LLM", "0") or "0").strip().lower()
            in {"1", "true", "yes", "y", "on"},
            snapshot_extra=self._hermes_snapshot_extra(),
        )
        if decision is None:
            return []
        try:
            if bool(getattr(decision, "latch_step", True)):
                setattr(pos, "_hermes_sl_last_step", float(decision.step_pct))
                setattr(pos, "_hermes_sl_last_ts", float(ts))
        except Exception:
            pass
        events: list[TradeEvent] = []
        if decision.decision == "EXIT":
            if pos.side == Side.LONG:
                pr = (mp - ep) / max(float(pos.risk_distance or 1e-8), 1e-8)
            else:
                pr = (ep - mp) / max(float(pos.risk_distance or 1e-8), 1e-8)
            evt = TradeEvent(
                event=EventType.CLOSE_HERMES_STOPLOSS,
                coin=self.coin,
                timestamp=str(int(ts * 1000)),
                bar_index=int(self._bar_idx or 0),
                side=pos.side,
                entry_price=round(ep, 8),
                close_price=round(mp, 8),
                pnl_r=round(pr, 4),
                stop_loss=round(float(pos.stop_loss or 0.0), 8),
                risk_distance=round(float(pos.risk_distance or 0.0), 8),
                best_r=round(float(pos.best_r or 0.0), 4),
            )
            setattr(evt, "instruction_source", "hermes_stoploss")
            setattr(evt, "audit_id", str(decision.audit_id))
            events.append(evt)
            logger.warning(
                "[HERMES_SL] %s EXIT step=%.0f loss=%.1f%% score=%.0f reason=%s",
                self.coin,
                float(decision.step_pct),
                float(decision.margin_loss_pct),
                float(decision.score),
                str(decision.reason)[:120],
            )
        elif decision.decision == "TIGHTEN":
            tp = float(decision.tighten_pct or 0.0)
            if tp > 0:
                # Pull stop toward entry by tighten_pct of remaining gap.
                if pos.side == Side.LONG:
                    new_sl = float(pos.stop_loss) + (ep - float(pos.stop_loss)) * tp
                else:
                    new_sl = float(pos.stop_loss) - (float(pos.stop_loss) - ep) * tp
                evt2 = self._trail_update_event(
                    new_tsl=float(new_sl),
                    timestamp=str(int(ts * 1000)),
                    bar_index=int(self._bar_idx or 0),
                    instruction_source="hermes_stoploss",
                )
                if evt2 is not None:
                    setattr(evt2, "audit_id", str(decision.audit_id))
                    events.append(evt2)
                    logger.info(
                        "[HERMES_SL] %s TIGHTEN step=%.0f new_stop=%.6f",
                        self.coin,
                        float(decision.step_pct),
                        float(evt2.new_trail_stop),
                    )
        return events

    def maybe_hermes_takeprofit_audit_by_mark(self, *, mark_price: float, now_ts: float = 0.0) -> list[TradeEvent]:
        """Hermes TP: after best ROI≥20%, audit at 10pt pullback; hard close at 20pt."""
        pos = self._position
        if pos is None or not bool(getattr(pos, "confirmed", False)):
            return []
        if bool(getattr(pos, "manual_custody", False)):
            return []
        if bool(getattr(pos, "_hermes_tp_adopt_block", False)):
            return []
        mp = float(mark_price or 0.0)
        if mp <= 0:
            return []
        try:
            from engine.hermes_takeprofit_audit import maybe_takeprofit_audit
        except Exception:
            return []
        cur = self._margin_roi_pct(mark_price=mp)
        if cur > float(pos.best_gain_pct or 0.0):
            pos.best_gain_pct = float(cur)
        best = float(pos.best_gain_pct or 0.0)
        side = "LONG" if pos.side == Side.LONG else "SHORT"
        pos_id = str(getattr(pos, "position_lifecycle_id", "") or getattr(pos, "entry_time", "") or self.coin)
        ts = float(now_ts or time.time())
        lev = float(self.live_leverage or 0.0)
        if lev <= 0:
            return []
        decision = maybe_takeprofit_audit(
            coin=self.coin,
            side=side,
            pos_id=pos_id,
            entry_price=float(pos.entry_price or 0.0),
            mark_price=mp,
            stop_loss=float(pos.stop_loss or 0.0),
            best_roi_pct=best,
            current_roi_pct=float(cur),
            hold_bars=int(max(0, int(self._bar_idx or 0) - int(pos.entry_bar or 0))),
            bar_ts_ms=int(ts * 1000),
            now_ts=ts,
            leverage=lev,
            last_dd_step=float(getattr(pos, "_hermes_tp_last_dd_step", 0.0) or 0.0),
            last_audit_ts=float(getattr(pos, "_hermes_tp_last_ts", 0.0) or 0.0),
            policy_llm_enabled=str(os.environ.get("V5_HERMES_TAKEPROFIT_USE_LLM", "0") or "0").strip().lower()
            in {"1", "true", "yes", "y", "on"},
            snapshot_extra=self._hermes_snapshot_extra(),
        )
        if decision is None:
            return []
        try:
            setattr(pos, "_hermes_tp_last_dd_step", float(max(10.0, int(decision.drawdown_pct // 10.0) * 10.0)))
            setattr(pos, "_hermes_tp_last_ts", float(ts))
        except Exception:
            pass
        events: list[TradeEvent] = []
        ep = float(pos.entry_price or 0.0)
        want = str(decision.decision or "")
        if want == "EXIT" and hold_with_trend(side):
            logger.info(
                "[HERMES_TP] %s skip EXIT on with-trend dd=%.1f%% — wait BTC reverse / hard stop",
                self.coin, float(decision.drawdown_pct),
            )
            want = "TIGHTEN" if float(decision.tighten_pct or 0.0) > 0 else "KEEP"
        if want == "EXIT":
            if pos.side == Side.LONG:
                pr = (mp - ep) / max(float(pos.risk_distance or 1e-8), 1e-8)
            else:
                pr = (ep - mp) / max(float(pos.risk_distance or 1e-8), 1e-8)
            evt = TradeEvent(
                event=EventType.CLOSE_HERMES_TAKEPROFIT,
                coin=self.coin,
                timestamp=str(int(ts * 1000)),
                bar_index=int(self._bar_idx or 0),
                side=pos.side,
                entry_price=round(ep, 8),
                close_price=round(mp, 8),
                pnl_r=round(pr, 4),
                stop_loss=round(float(pos.stop_loss or 0.0), 8),
                risk_distance=round(float(pos.risk_distance or 0.0), 8),
                best_r=round(float(pos.best_r or 0.0), 4),
            )
            setattr(evt, "instruction_source", "hermes_takeprofit")
            setattr(evt, "audit_id", str(decision.audit_id))
            events.append(evt)
            logger.warning(
                "[HERMES_TP] %s EXIT best=%.1f%% cur=%.1f%% dd=%.1f%% reason=%s",
                self.coin,
                float(decision.best_roi_pct),
                float(decision.current_roi_pct),
                float(decision.drawdown_pct),
                str(decision.reason)[:120],
            )
        elif want == "TIGHTEN":
            # Lock more profit: raise floor toward current ROI by tighten fraction of dd.
            locked = max(0.0, float(decision.current_roi_pct) + float(decision.drawdown_pct) * float(decision.tighten_pct or 0.0))
            # Prefer locking at least current - small buffer
            locked = max(locked, float(decision.current_roi_pct) * 0.5)
            new_sl = self._stop_from_margin_roi(locked_roi_pct=locked)
            evt2 = self._trail_update_event(
                new_tsl=float(new_sl),
                timestamp=str(int(ts * 1000)),
                bar_index=int(self._bar_idx or 0),
                instruction_source="hermes_takeprofit",
            )
            if evt2 is not None:
                setattr(evt2, "audit_id", str(decision.audit_id))
                events.append(evt2)
                logger.info(
                    "[HERMES_TP] %s TIGHTEN best=%.1f%% cur=%.1f%% dd=%.1f%% new_stop=%.6f",
                    self.coin,
                    float(decision.best_roi_pct),
                    float(decision.current_roi_pct),
                    float(decision.drawdown_pct),
                    float(evt2.new_trail_stop),
                )
        else:
            logger.info(
                "[HERMES_TP] %s %s best=%.1f%% cur=%.1f%% dd=%.1f%% score=%.0f reason=%s",
                self.coin,
                str(decision.decision),
                float(decision.best_roi_pct),
                float(decision.current_roi_pct),
                float(decision.drawdown_pct),
                float(decision.score),
                str(decision.reason)[:120],
            )
        return events

    def mark_hermes_stop_apply_failed(self, audit_id: str = "") -> None:
        _ = audit_id

    def mark_hermes_tp_apply_failed(self, audit_id: str = "") -> None:
        _ = audit_id

    def confirm_hermes_stop_applied(self, audit_id: str = "") -> None:
        _ = audit_id

    def confirm_hermes_tp_applied(self, audit_id: str = "") -> None:
        _ = audit_id

    def _maybe_trend_native_exit(self, bar: Bar, pos: OpenPosition, hold_bars: int):
        """TREND-native exits: leave STRONG or 4H structure break. No MR fallback."""
        src = str(getattr(pos, "engine_source", "") or "").upper().strip()
        if src != "TREND":
            return None
        if str(getattr(pos, "entry_mode", "") or "").upper().strip() == "FAST_PROBE":
            # FAST_PROBE is not a NORMAL_TREND book; never MR-ladder, never old-regime leave.
            return None
        invalidate = False
        why = ""
        reg = str(self._current_regime() or "").upper()
        pos_reg = str(getattr(pos, "regime", "") or "").upper()
        strong = {"STRONG_UP", "STRONG_UPTREND", "STRONG_DOWN", "STRONG_DOWNTREND"}
        snap = None
        try:
            snap = self._htf.snapshot()
        except Exception:
            snap = None
        e50_4h = float(getattr(snap, "ema50_4h", 0.0) or 0.0) if snap is not None else 0.0
        e200_4h = float(getattr(snap, "ema200_4h", 0.0) or 0.0) if snap is not None else 0.0
        slope = float(getattr(snap, "ema_slope_4h", 0.0) or 0.0) if snap is not None else 0.0
        ema_still_up = e50_4h > 0 and e200_4h > 0 and e50_4h > e200_4h and slope >= 0
        ema_still_dn = e50_4h > 0 and e200_4h > 0 and e50_4h < e200_4h and slope <= 0
        decision_reason = str(getattr(getattr(self, "_router_decision", None), "reason", "") or "")
        # 3m ADX can collapse on a smooth 4H grind (HYPE 56.4 -> 17.9 in 34 bars)
        # while HHHL / EMA50>EMA200 still holds. That is not a leave-STRONG.
        adx_only_leave = "htf_strong_adx_veto" in decision_reason
        hold_adx_flicker = adx_only_leave and (
            (pos.side == Side.LONG and ema_still_up)
            or (pos.side == Side.SHORT and ema_still_dn)
        )
        if reg not in strong:
            if not hold_adx_flicker:
                invalidate, why = True, "regime_leave"
        elif pos_reg in {"STRONG_UP", "STRONG_UPTREND"} and reg in {"STRONG_DOWN", "STRONG_DOWNTREND"}:
            invalidate, why = True, "regime_flip"
        elif pos_reg in {"STRONG_DOWN", "STRONG_DOWNTREND"} and reg in {"STRONG_UP", "STRONG_UPTREND"}:
            invalidate, why = True, "regime_flip"
        if (not invalidate) and snap is not None:
            struct = str(getattr(snap, "structure", "") or "")
            # Lagging 2-bar LHLL during a new 4H uptrend must not scratch a LONG.

            if pos.side == Side.LONG and struct == "LHLL" and not ema_still_up:
                invalidate, why = True, "htf_structure_break"
            elif pos.side == Side.SHORT and struct == "HHHL" and not ema_still_dn:
                invalidate, why = True, "htf_structure_break"
        # breakout_lost is off by default (0). Old 0.35ATR scratch is disabled.
        try:
            bo_buf = float(os.environ.get("V5_TREND_BREAKOUT_LOST_ATR", "0") or 0)
        except (TypeError, ValueError):
            bo_buf = 0.0
        atr = self._cur_atr
        bo = float(getattr(pos, "breakout_price", 0.0) or 0.0)
        if (not invalidate) and bo_buf > 0 and bo > 0 and atr == atr and atr > 0:
            if pos.side == Side.LONG and bar.close < bo - bo_buf * atr:
                invalidate, why = True, "breakout_lost"
            elif pos.side == Side.SHORT and bar.close > bo + bo_buf * atr:
                invalidate, why = True, "breakout_lost"
        try:
            max_hold = int(float(os.environ.get("V5_TREND_MAX_HOLD_BARS", "0") or 0))
        except (TypeError, ValueError):
            max_hold = 0
        # 0 means unlimited — do NOT fall back to MR max_hold_bars.
        if (not invalidate) and max_hold > 0 and hold_bars >= max_hold:
            invalidate, why = True, "max_hold"
        e200 = float(getattr(self, "_ema_200", 0.0) or 0.0)
        if math.isnan(atr):
            atr = 0.0
        if not invalidate:
            return None
        side_s = "LONG" if pos.side == Side.LONG else "SHORT"
        if hold_with_trend(side_s):
            logger.info(
                "[TREND_EXIT] %s skip with-trend why=%s — wait BTC reverse / hard stop",
                self.coin, why,
            )
            return None
        sd = pos.risk_distance
        ep = pos.entry_price
        close_price = bar.close
        if pos.side == Side.LONG:
            pr = (close_price - ep) / sd if sd else 0.0
        else:
            pr = (ep - close_price) / sd if sd else 0.0
        if sd:
            pr -= ep * pos.cost_per_side / sd
        logger.info(
            "[TREND_EXIT] %s %s why=%s px=%.6f ema200=%.6f atr=%.6f",
            self.coin, pos.side.value, why, close_price, e200, atr,
        )
        return self._close_event(bar, EventType.CLOSE_TREND_INVALIDATE, close_price, pr, hold_bars)

    def seed_trend_position(
        self,
        *,
        side: Side,
        entry_price: float,
        stop_loss: float,
        risk_distance: float,
        entry_price_raw: float = 0.0,
        breakout_price: float = 0.0,
        regime: str = "",
        confirmed: bool = False,
        entry_time: float = 0.0,
        bar_index: int | None = None,
        entry_mode: str = "",
    ) -> None:
        """Attach a TREND continuation fill to the local book (one position max)."""
        if self._position is not None:
            return
        ep = float(entry_price or 0.0)
        sl = float(stop_loss or 0.0)
        rd = float(risk_distance or 0.0)
        if rd <= 0 and ep > 0 and sl > 0:
            rd = abs(ep - sl)
        self._position = OpenPosition(
            side=side,
            entry_bar=int(bar_index if bar_index is not None else self._bar_idx or 0),
            entry_price=ep,
            entry_price_raw=float(entry_price_raw or ep),
            stop_loss=sl,
            risk_distance=max(rd, 1e-12),
            best_r=0.0,
            cost_per_side=float(self.cost_per_side or 0.0),
            entry_time=float(entry_time or time.time()),
            confirmed=bool(confirmed),
            engine_source="TREND",
            regime=str(regime or self._current_regime()),
            breakout_price=float(breakout_price or 0.0),
            entry_mode=str(entry_mode or ""),
        )
        try:
            from engine.orthogonal.runtime import stamp_open_lot
            stamp_open_lot(
                self,
                origin_engine="TREND",
                entry_mode=str(entry_mode or ""),
                entry_direction=side.value,
            )
        except Exception:
            if self._position is not None and not getattr(self._position, "origin_engine", ""):
                self._position.origin_engine = "TREND"
                self._position.entry_mode_at_open = str(entry_mode or "")
                self._position.entry_direction = side.value
        self._clear_pending()

    def abort_open(self, *, force: bool = False) -> None:
        """中止未成交开仓：清 pending，并丢弃未 confirmed 的本地幽灵仓。

        ``_try_open`` 会先写入 ``_position`` 再发 OPEN_*；若 agent 侧风控/下单失败
        只清 pending 会留下 internal=OPEN / exchange=NONE，触发 desync 假成交。
        已 ``confirm_open_filled`` 的真实持仓不受影响。
        CONFIRMED unique candidate is kept so overlay/quality reject does not re-wait.
        ``force=True`` (MAJOR_TREND T0) clears even a CONFIRMED MR candidate.
        """
        st = str(getattr(self, "_pending_stage", "") or "")
        keep = (not force) and st == "CONFIRMED" and int(getattr(self, "_pending_signal_bar", -1)) >= 0
        if not keep:
            self._clear_pending()
        pos = self._position
        if pos is not None and (not bool(getattr(pos, "confirmed", False))):
            try:
                from engine.live.hold_trail_skip import isolate_lifecycle, lifecycle_id_of

                isolate_lifecycle(self, reason="abort_unconfirmed", lifecycle_id=lifecycle_id_of(pos))
            except Exception:
                pass
            self._position = None
            # Do not bump _last_exit_bar / flatten cooldown — open never filled.

    def force_flatten(self) -> None:
        """强制平仓"""
        if self._position is not None:
            try:
                from engine.live.hold_trail_skip import isolate_lifecycle, lifecycle_id_of

                isolate_lifecycle(
                    self,
                    reason="force_clear",
                    lifecycle_id=lifecycle_id_of(self._position),
                )
            except Exception:
                pass
            try:
                from engine.hermes_stoploss_audit import clear_stoploss_latch

                side_s = "LONG" if self._position.side == Side.LONG else "SHORT"
                clear_stoploss_latch(coin=str(self.coin or ""), side=side_s)
            except Exception:
                pass
            self._force_flatten_pending = True
            self._last_flatten_ts = time.time()  # 记录平仓时间
        self._position = None
        self._last_exit_bar = self._bar_idx

    def confirm_flatten_complete(self) -> None:
        """确认平仓完成，用于解除防双向开单锁定"""
        self._force_flatten_pending = False
        self._last_flatten_ts = 0.0  # 重置，允许新开仓
