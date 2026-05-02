"""
Direction Fuse Module (V5 Live Stable - 保险丝层)

基于入场后早期 MAE (最大不利波动) 的同向失败熔断机制.

规范 (定版):
  - 触发口径: 入场后 N=20 根 3m bar 内, MAE_R <= -0.5R 视为失败 (每笔最多记一次)
  - 计数范围: 全局同向 (跨币种), fail_long / fail_short
  - 触发条件: fail_dir >= 3 进入保护态, 持续 120 分钟
  - 保护动作 (仅阈值): omega_low += 0.3, edge_thr *= 0.7
  - 恢复机制: 保护态内一笔同向合格入场 -> 清零并解除; 否则 120min 自动解除
  - 超强信号豁免: omega >= omega_low + 1.0 OR 贴边程度严格于 edge_thr*0.7

铁律:
  - 本层仅调阈值/降频, 不改方向, 不改信号, 不硬禁方向.
"""

from __future__ import annotations

import logging
import os
import threading
import time
from dataclasses import dataclass, field
from typing import Optional

logger = logging.getLogger("direction_fuse")
logger.propagate = False
if str(os.environ.get("V5_DIAGNOSTICS_LOG_DISABLE", "") or "").strip().lower() in {"1", "true", "yes", "y", "on"}:
    logger.disabled = True


# ── 定版参数 ────────────────────────────────────────────────────────────────
WINDOW_BARS = 20           # MAE 观察窗口 (≈ 60m @ 3m)
FAIL_R_THRESHOLD = -0.5    # MAE_R 失败阈值
FAIL_COUNT_TRIGGER = 3     # 同向失败计数触发保护态
PROTECT_DURATION_SEC = 120 * 60  # 保护态持续时间 (秒)
OMEGA_LOW_DELTA = 0.3      # 保护态: omega_low 抬高
EDGE_THR_MULT = 0.7        # 保护态: edge_thr 收紧系数
STRONG_OMEGA_DELTA = 1.0   # 超强信号豁免: omega >= omega_low + 1.0


def _norm_side(side: str) -> str:
    s = str(side or "").upper()
    if s in {"LONG", "BUY"}:
        return "LONG"
    if s in {"SHORT", "SELL"}:
        return "SHORT"
    return s


@dataclass
class FuseEntry:
    """单笔入场的 MAE 跟踪条目"""
    symbol: str
    side: str  # LONG / SHORT
    entry_price: float
    risk_distance: float
    entry_bar: int
    entry_ts: float
    bars_elapsed: int = 0
    max_adverse_r: float = 0.0   # 最不利 R, 始终 <= 0
    failed: bool = False         # 本笔是否已记为失败 (去重)
    finalized: bool = False      # 本笔是否已收尾


@dataclass
class _ProtectionState:
    fail_long: int = 0
    fail_short: int = 0
    protect_long_until: float = 0.0
    protect_short_until: float = 0.0
    last_reason: str = ""


class DirectionFuse:
    """全局同向失败熔断 (线程安全单例).

    使用方式:
      - 开仓成交确认时: DirectionFuse.register_entry(...)
      - 每根 bar 更新时: DirectionFuse.update_mae(symbol, high, low)
      - 持仓平仓或窗口到期: DirectionFuse.finalize(symbol)
      - 信号层查阈值: DirectionFuse.get_threshold_adjustments(side, omega, edge)
    """

    _lock = threading.Lock()
    _state = _ProtectionState()
    _entries: dict[str, FuseEntry] = {}  # key = symbol

    # ── 注册/更新/收尾 ────────────────────────────────────────────────────
    @classmethod
    def register_entry(
        cls,
        symbol: str,
        side: str,
        entry_price: float,
        risk_distance: float,
        entry_bar: int,
        entry_ts: Optional[float] = None,
    ) -> None:
        """开仓确认后登记一笔 fuse 条目 (若已有则覆盖)."""
        s = _norm_side(side)
        if s not in {"LONG", "SHORT"}:
            return
        if entry_price <= 0 or risk_distance <= 0:
            return
        with cls._lock:
            cls._entries[symbol] = FuseEntry(
                symbol=symbol,
                side=s,
                entry_price=float(entry_price),
                risk_distance=float(risk_distance),
                entry_bar=int(entry_bar),
                entry_ts=float(entry_ts if entry_ts is not None else time.time()),
            )
        logger.info(
            "[FUSE] registered entry: %s %s entry=%.8f sd=%.8f bar=%d",
            symbol, s, entry_price, risk_distance, entry_bar,
        )

    @classmethod
    def update_mae(cls, symbol: str, high: float, low: float) -> None:
        """每根 bar 更新该 symbol 活跃条目的 MAE.

        LONG:  mae_r = (low  - entry) / sd
        SHORT: mae_r = (entry - high) / sd
        若窗口内首次达到 FAIL_R_THRESHOLD, 记一次失败 (去重, 每笔最多一次).
        """
        with cls._lock:
            entry = cls._entries.get(symbol)
            if entry is None or entry.finalized:
                return

            sd = entry.risk_distance
            if sd <= 0:
                return

            if entry.side == "LONG":
                mae_r = (float(low) - entry.entry_price) / sd
            else:
                mae_r = (entry.entry_price - float(high)) / sd

            if mae_r < entry.max_adverse_r:
                entry.max_adverse_r = mae_r

            entry.bars_elapsed += 1

            # 失败判定 (每笔最多记一次)
            if not entry.failed and entry.bars_elapsed <= WINDOW_BARS and mae_r <= FAIL_R_THRESHOLD:
                entry.failed = True
                if entry.side == "LONG":
                    cls._state.fail_long += 1
                else:
                    cls._state.fail_short += 1
                logger.warning(
                    "[FUSE] fail recorded: %s %s mae_r=%.3f bars=%d -> fail_long=%d fail_short=%d",
                    symbol, entry.side, mae_r, entry.bars_elapsed,
                    cls._state.fail_long, cls._state.fail_short,
                )
                cls._maybe_arm_protection_locked(entry.side, reason=f"3+ early-fail {entry.side} cluster")

            # 窗口到期自动收尾
            if entry.bars_elapsed >= WINDOW_BARS and not entry.finalized:
                cls._finalize_locked(symbol, reason="window_elapsed")

    @classmethod
    def finalize(cls, symbol: str, reason: str = "closed") -> None:
        """平仓或其它原因收尾某条目."""
        with cls._lock:
            cls._finalize_locked(symbol, reason)

    @classmethod
    def _finalize_locked(cls, symbol: str, reason: str) -> None:
        entry = cls._entries.get(symbol)
        if entry is None or entry.finalized:
            return
        entry.finalized = True
        side = entry.side
        # 慢恢复: 未失败 & 窗口内 -> 同向计数 -1 & 若在保护态, 立即清零解除
        if not entry.failed:
            if side == "LONG":
                cls._state.fail_long = max(0, cls._state.fail_long - 1)
            else:
                cls._state.fail_short = max(0, cls._state.fail_short - 1)

            # 保护态内出现 1 笔合格同向入场 -> 立即清零解除
            now = time.time()
            if side == "LONG" and cls._state.protect_long_until > now:
                cls._state.fail_long = 0
                cls._state.protect_long_until = 0.0
                logger.warning("[FUSE] LONG protection released by qualifying entry: %s", symbol)
            elif side == "SHORT" and cls._state.protect_short_until > now:
                cls._state.fail_short = 0
                cls._state.protect_short_until = 0.0
                logger.warning("[FUSE] SHORT protection released by qualifying entry: %s", symbol)

        logger.info(
            "[FUSE] finalize %s side=%s reason=%s failed=%s mae_r=%.3f bars=%d",
            symbol, side, reason, entry.failed, entry.max_adverse_r, entry.bars_elapsed,
        )

    # ── 保护态 ────────────────────────────────────────────────────────────
    @classmethod
    def _maybe_arm_protection_locked(cls, side: str, reason: str) -> None:
        now = time.time()
        if side == "LONG" and cls._state.fail_long >= FAIL_COUNT_TRIGGER:
            if cls._state.protect_long_until <= now:
                cls._state.protect_long_until = now + PROTECT_DURATION_SEC
                cls._state.last_reason = reason
                logger.warning(
                    "[FUSE] ARM LONG protection: fail_long=%d duration=%dmin reason=%s",
                    cls._state.fail_long, PROTECT_DURATION_SEC // 60, reason,
                )
        elif side == "SHORT" and cls._state.fail_short >= FAIL_COUNT_TRIGGER:
            if cls._state.protect_short_until <= now:
                cls._state.protect_short_until = now + PROTECT_DURATION_SEC
                cls._state.last_reason = reason
                logger.warning(
                    "[FUSE] ARM SHORT protection: fail_short=%d duration=%dmin reason=%s",
                    cls._state.fail_short, PROTECT_DURATION_SEC // 60, reason,
                )

    @classmethod
    def _auto_expire_locked(cls) -> None:
        now = time.time()
        if cls._state.protect_long_until and cls._state.protect_long_until <= now:
            cls._state.protect_long_until = 0.0
            logger.warning("[FUSE] LONG protection auto-expired")
        if cls._state.protect_short_until and cls._state.protect_short_until <= now:
            cls._state.protect_short_until = 0.0
            logger.warning("[FUSE] SHORT protection auto-expired")

    @classmethod
    def is_protected(cls, side: str) -> tuple[bool, float]:
        """返回 (是否处于保护态, 剩余秒数)."""
        s = _norm_side(side)
        with cls._lock:
            cls._auto_expire_locked()
            now = time.time()
            if s == "LONG":
                remaining = max(0.0, cls._state.protect_long_until - now)
            elif s == "SHORT":
                remaining = max(0.0, cls._state.protect_short_until - now)
            else:
                return (False, 0.0)
            return (remaining > 0, remaining)

    # ── 阈值调整 (信号层使用) ─────────────────────────────────────────────
    @classmethod
    def get_threshold_adjustments(
        cls, side: str, omega: float, base_omega_low: float, base_edge_thr: float,
    ) -> dict:
        """在保护态内返回抬高的 omega_low / 收紧的 edge_thr.

        超强信号豁免: omega >= base_omega_low + STRONG_OMEGA_DELTA.
        """
        s = _norm_side(side)
        protected, remaining = cls.is_protected(s)
        effective_omega_low = float(base_omega_low)
        effective_edge_thr = float(base_edge_thr)
        exempt = False
        if protected:
            # 超强信号豁免 (仅豁免阈值抬升, 不豁免方向层)
            if float(omega) >= float(base_omega_low) + STRONG_OMEGA_DELTA:
                exempt = True
            else:
                effective_omega_low = float(base_omega_low) + OMEGA_LOW_DELTA
                effective_edge_thr = float(base_edge_thr) * EDGE_THR_MULT
        return {
            "side": s,
            "protected": protected,
            "exempt": exempt,
            "remaining_sec": remaining,
            "effective_omega_low": effective_omega_low,
            "effective_edge_thr": effective_edge_thr,
            "base_omega_low": float(base_omega_low),
            "base_edge_thr": float(base_edge_thr),
        }

    # ── 状态快照 (可观测性) ─────────────────────────────────────────────
    @classmethod
    def snapshot(cls) -> dict:
        with cls._lock:
            cls._auto_expire_locked()
            now = time.time()
            return {
                "fail_long": cls._state.fail_long,
                "fail_short": cls._state.fail_short,
                "protect_long_remaining_sec": max(0.0, cls._state.protect_long_until - now),
                "protect_short_remaining_sec": max(0.0, cls._state.protect_short_until - now),
                "last_reason": cls._state.last_reason,
                "active_entries": {
                    sym: {
                        "side": e.side,
                        "bars_elapsed": e.bars_elapsed,
                        "max_adverse_r": e.max_adverse_r,
                        "failed": e.failed,
                        "finalized": e.finalized,
                    }
                    for sym, e in cls._entries.items()
                    if not e.finalized
                },
                "params": {
                    "window_bars": WINDOW_BARS,
                    "fail_r_threshold": FAIL_R_THRESHOLD,
                    "fail_count_trigger": FAIL_COUNT_TRIGGER,
                    "protect_duration_min": PROTECT_DURATION_SEC // 60,
                    "omega_low_delta": OMEGA_LOW_DELTA,
                    "edge_thr_mult": EDGE_THR_MULT,
                    "strong_omega_delta": STRONG_OMEGA_DELTA,
                },
            }

    @classmethod
    def reset(cls) -> None:
        """测试用: 重置状态."""
        with cls._lock:
            cls._state = _ProtectionState()
            cls._entries = {}
