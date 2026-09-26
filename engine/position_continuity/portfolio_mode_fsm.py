"""组合 portfolio_mode 与 capacity_state 分离的状态机（影子 / V1）。

槽位数量决定还能不能加仓；趋势有效性决定是否继续坐车；热点排名不决定谁下车。
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Any, Iterable

from engine.position_continuity.trend_lifecycle import (
    PHASE_EXPANSION,
    PHASE_EXTENDED,
    PHASE_EXHAUSTION,
    PHASE_FRESH,
    PORTFOLIO_BUILD,
    PORTFOLIO_HOLD_LOCKED,
    PORTFOLIO_RELEASE,
)

PORTFOLIO_RANGE = "RANGE"

_LOCK_CHECKPOINTS_DEFAULT = 2
_RELEASE_CHECKPOINTS_DEFAULT = 2
_MIN_SAME_DIR_FOR_LOCK_DEFAULT = 2


def _env_int(name: str, default: int) -> int:
    try:
        return int(float(os.environ.get(name, str(default)) or default))
    except (TypeError, ValueError):
        return int(default)


def lock_checkpoint_need() -> int:
    return max(1, _env_int("V5_PORTFOLIO_LOCK_CHECKPOINTS", _LOCK_CHECKPOINTS_DEFAULT))


def release_checkpoint_need() -> int:
    return max(1, _env_int("V5_PORTFOLIO_RELEASE_CHECKPOINTS", _RELEASE_CHECKPOINTS_DEFAULT))


def min_same_dir_for_lock() -> int:
    return max(1, _env_int("V5_PORTFOLIO_LOCK_MIN_SAME_DIR", _MIN_SAME_DIR_FOR_LOCK_DEFAULT))


def capacity_state_label(same_dir: int, max_slots: int) -> str:
    m = max(1, int(max_slots or 4))
    n = max(0, min(int(same_dir or 0), m))
    return f"{n}/{m}"


@dataclass
class HardReleaseSignals:
    """立即进入 TREND_RELEASE，不等待迟滞。"""

    btc_reversal_confirmed: bool = False
    portfolio_direction_invalid: bool = False
    breadth_structure_broken: bool = False
    data_unknown_risk_shrink: bool = False

    def any_hard(self) -> bool:
        return bool(
            self.btc_reversal_confirmed
            or self.portfolio_direction_invalid
            or self.breadth_structure_broken
            or self.data_unknown_risk_shrink
        )


@dataclass
class TrendTickInput:
    """单个完成检查点（例如一根 3m）上的组合趋势证据。"""

    trend_permitted: bool = False
    trend_direction: str = ""  # LONG / SHORT / ""
    phase: str = ""
    regime: str = ""
    data_quality: str = "FRESH"
    trend_valid: bool = False  # 本检查点仍认定趋势有效（方向未失效）

    def build_eligible(self) -> bool:
        if not self.trend_permitted:
            return False
        q = str(self.data_quality or "").upper()
        if q in {"STALE", "UNKNOWN"}:
            return False
        reg = str(self.regime or "").upper()
        if reg in {"TRANSITION", "STALE", ""}:
            return False
        ph = str(self.phase or "").upper()
        if ph in {PHASE_EXTENDED, PHASE_EXHAUSTION}:
            return False
        return ph in {PHASE_FRESH, PHASE_EXPANSION, ""}


@dataclass
class PortfolioModeSnapshot:
    portfolio_mode: str = PORTFOLIO_RANGE
    capacity_same_dir: int = 0
    capacity_max: int = 4
    frozen_symbols: frozenset[str] = field(default_factory=frozenset)
    trend_valid_streak: int = 0
    trend_invalid_streak: int = 0
    release_cause: str = ""
    last_reason: str = ""

    @property
    def capacity_state(self) -> str:
        return capacity_state_label(self.capacity_same_dir, self.capacity_max)

    def to_dict(self) -> dict[str, Any]:
        return {
            "portfolio_mode": self.portfolio_mode,
            "capacity_state": self.capacity_state,
            "capacity_same_dir": self.capacity_same_dir,
            "capacity_max": self.capacity_max,
            "frozen_symbols": sorted(self.frozen_symbols),
            "trend_valid_streak": self.trend_valid_streak,
            "trend_invalid_streak": self.trend_invalid_streak,
            "release_cause": self.release_cause,
            "last_reason": self.last_reason,
        }


def _norm_symbols(symbols: Iterable[str]) -> frozenset[str]:
    return frozenset(str(s or "").upper().strip() for s in symbols if str(s or "").strip())


def rotation_blocked_for_symbol(symbol: str, snap: PortfolioModeSnapshot) -> tuple[bool, str]:
    """满槽/LOCKED 下不得为热点替换冻结品种。"""
    sym = str(symbol or "").upper().strip()
    if snap.portfolio_mode != PORTFOLIO_HOLD_LOCKED:
        return False, ""
    if sym and sym in snap.frozen_symbols:
        return True, f"FrozenSymbolNoRotation({sym})"
    return False, ""


def may_fill_empty_slot(snap: PortfolioModeSnapshot) -> bool:
    """LOCKED 后仍可向空槽补新鲜候选；不为形式满槽追高。"""
    if snap.portfolio_mode in {PORTFOLIO_RANGE, PORTFOLIO_RELEASE}:
        return snap.portfolio_mode == PORTFOLIO_BUILD  # RELEASE: no new
    if snap.capacity_same_dir >= snap.capacity_max:
        return False
    return snap.portfolio_mode in {PORTFOLIO_BUILD, PORTFOLIO_HOLD_LOCKED}


def _apply_streaks(snap: PortfolioModeSnapshot, tick: TrendTickInput) -> None:
    if tick.trend_valid:
        snap.trend_valid_streak += 1
        snap.trend_invalid_streak = 0
    else:
        snap.trend_invalid_streak += 1
        snap.trend_valid_streak = 0


def _lock_condition(snap: PortfolioModeSnapshot, same_dir_symbols: Iterable[str]) -> bool:
    n = int(snap.capacity_same_dir or 0)
    need_cp = lock_checkpoint_need()
    min_n = min_same_dir_for_lock()
    path_a = n >= min_n and snap.trend_valid_streak >= need_cp
    path_b = n >= int(snap.capacity_max or 4)
    return path_a or path_b


def step_portfolio_mode(
    snap: PortfolioModeSnapshot,
    *,
    tick: TrendTickInput,
    hard: HardReleaseSignals | None = None,
    same_dir_symbols: Iterable[str] = (),
    target_capacity_max: int | None = None,
) -> PortfolioModeSnapshot:
    """推进一个完成检查点。不设置最短持仓 bar，仅组合状态迟滞。"""
    hard = hard or HardReleaseSignals()
    out = PortfolioModeSnapshot(
        portfolio_mode=snap.portfolio_mode,
        capacity_same_dir=int(snap.capacity_same_dir or 0),
        capacity_max=int(target_capacity_max or snap.capacity_max or 4),
        frozen_symbols=frozenset(snap.frozen_symbols),
        trend_valid_streak=int(snap.trend_valid_streak or 0),
        trend_invalid_streak=int(snap.trend_invalid_streak or 0),
        release_cause=str(snap.release_cause or ""),
        last_reason="",
    )
    syms = _norm_symbols(same_dir_symbols)
    out.capacity_same_dir = len(syms) if syms else out.capacity_same_dir

    if hard.any_hard():
        out.portfolio_mode = PORTFOLIO_RELEASE
        out.frozen_symbols = frozenset()
        out.release_cause = (
            "btc_reversal"
            if hard.btc_reversal_confirmed
            else "direction_invalid"
            if hard.portfolio_direction_invalid
            else "breadth_broken"
            if hard.breadth_structure_broken
            else "data_unknown_shrink"
        )
        out.last_reason = f"hard_release:{out.release_cause}"
        return out

    _apply_streaks(out, tick)
    need_rel = release_checkpoint_need()

    if out.portfolio_mode == PORTFOLIO_RELEASE:
        if tick.build_eligible() and tick.trend_valid:
            out.portfolio_mode = PORTFOLIO_BUILD
            out.release_cause = ""
            out.last_reason = "release_to_build"
        else:
            out.last_reason = "stay_release"
        return out

    if out.portfolio_mode == PORTFOLIO_RANGE:
        if tick.build_eligible():
            out.portfolio_mode = PORTFOLIO_BUILD
            out.last_reason = "range_to_build"
        return out

    if out.portfolio_mode == PORTFOLIO_BUILD:
        if out.trend_invalid_streak >= need_rel:
            out.portfolio_mode = PORTFOLIO_RELEASE
            out.frozen_symbols = frozenset()
            out.release_cause = "trend_invalid_streak"
            out.last_reason = "build_to_release_streak"
            return out
        if _lock_condition(out, syms):
            out.portfolio_mode = PORTFOLIO_HOLD_LOCKED
            out.frozen_symbols = syms
            out.last_reason = "build_to_locked"
        return out

    if out.portfolio_mode == PORTFOLIO_HOLD_LOCKED:
        if out.trend_invalid_streak >= need_rel:
            out.portfolio_mode = PORTFOLIO_RELEASE
            out.frozen_symbols = frozenset()
            out.release_cause = "trend_invalid_streak"
            out.last_reason = "locked_to_release_streak"
            return out
        # 新成交品种加入冻结集（不可被轮换），空槽仍可后续补入
        out.frozen_symbols = out.frozen_symbols | syms
        out.last_reason = "stay_locked"
        return out

    return out
