"""双时钟：完成 3m K 线推进 streak；heartbeat 仅观测；硬事件独立入口。

DUAL CLOCK CONTRACT = IMPLEMENTED / NEEDS HARDENING
SHADOW = ALLOWED | ENFORCE = DENIED（影子文件非生产真值）
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from engine.position_continuity.contract import CONTRACT_VERSION
from engine.position_continuity.portfolio_mode_fsm import (
    HardReleaseSignals,
    PortfolioModeSnapshot,
    TrendTickInput,
    step_portfolio_mode,
)
from engine.position_continuity.trend_lifecycle import PORTFOLIO_RELEASE

STATE_RECOVERY_UNKNOWN = "STATE_RECOVERY_UNKNOWN"
CLOCK_GAP_UNKNOWN = "CLOCK_GAP_UNKNOWN"
IDEMPOTENT_NOOP = "IDEMPOTENT_NOOP"
CHECKPOINT_ADVANCED = "CHECKPOINT_ADVANCED"
TREND_INVALIDATION_EVENT = "TREND_INVALIDATION_EVENT"
TREND_SUPPORT_EVENT = "TREND_SUPPORT_EVENT"
RISK_INTERRUPT_EVENT = "RISK_INTERRUPT_EVENT"
HEARTBEAT_OBSERVE = "HEARTBEAT_OBSERVE"

INTERRUPT_NONE = "NONE"
INTERRUPT_ACTIVE = "ACTIVE"
INTERRUPT_CLEAR_PENDING = "CLEAR_PENDING"

SHADOW_SCHEMA_VERSION = "portfolio_mode_shadow_v2"
BAR_INTERVAL_MS = 180_000
BAR_GAP_TOLERANCE_MS = 30_000

_BOOT_ID = str(uuid.uuid4())

OPERATIONAL_NONE = ""
LIQUIDATION_RISK = "LIQUIDATION_RISK"
ACCOUNT_RISK = "ACCOUNT_RISK"
PROTECTION_ABNORMAL = "PROTECTION_ABNORMAL"
DATA_UNKNOWN_SHRINK = "DATA_UNKNOWN_SHRINK"

INVALIDATION_BTC_REVERSAL = "btc_reversal_confirmed"
INVALIDATION_PORTFOLIO_DIRECTION = "portfolio_direction_invalid"
INVALIDATION_BREADTH = "breadth_structure_broken"


def _env_truthy(name: str, default: str) -> bool:
    return str(os.environ.get(name, default) or default).strip().lower() in {
        "1", "true", "yes", "y", "on",
    }


def portfolio_clock_symbol() -> str:
    return str(os.environ.get("V5_PORTFOLIO_CLOCK_SYMBOL", "BTCUSDT") or "BTCUSDT").upper().strip()


def shadow_enabled() -> bool:
    return _env_truthy("V5_PORTFOLIO_MODE_SHADOW", "1")


def enforce_enabled() -> bool:
    return _env_truthy("V5_PORTFOLIO_MODE_ENFORCE", "0")


def _shadow_path(state_dir: str | Path | None = None) -> Path:
    if state_dir:
        return Path(state_dir) / "portfolio_mode_shadow.json"
    raw = os.environ.get("V5_STATE_DIR", "state_live")
    return Path(raw) / "portfolio_mode_shadow.json"


def _tick_hash(tick: TrendTickInput, symbols: Iterable[str]) -> str:
    syms = sorted({str(s or "").upper() for s in symbols if str(s or "").strip()})
    payload = {
        "trend_permitted": tick.trend_permitted,
        "trend_direction": tick.trend_direction,
        "phase": tick.phase,
        "regime": tick.regime,
        "data_quality": tick.data_quality,
        "trend_valid": tick.trend_valid,
        "symbols": syms,
    }
    raw = json.dumps(payload, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()[:16]


@dataclass(frozen=True)
class HardEvent:
    event_id: str
    event_class: str  # TREND_INVALIDATION_EVENT | RISK_INTERRUPT_EVENT
    event_subtype: str
    event_market_time_ms: int
    arrival_time_ms: int
    input_hash: str = ""


@dataclass
class PortfolioModePersisted:
    snap: PortfolioModeSnapshot = field(default_factory=PortfolioModeSnapshot)
    observed_direction: str = ""
    observed_phase: str = ""
    observed_data_quality: str = "FRESH"
    latest_observation_trend_valid: bool = True
    last_evaluation_wall_ms: int = 0
    soft_release_hint: bool = False
    operational_interrupt: str = OPERATIONAL_NONE
    interrupt_state: str = INTERRUPT_NONE
    interrupt_recovery_streak: int = 0
    clock_gap_flag: str = ""
    streak_frozen: bool = False
    last_checkpoint_bar_close_ms: int = 0
    last_checkpoint_input_hash: str = ""
    last_heartbeat_wall_ms: int = 0
    last_hard_event_id: str = ""
    processed_hard_event_ids: list[str] = field(default_factory=list)
    active_interrupts: dict[str, dict[str, Any]] = field(default_factory=dict)
    pending_ledger_rows: list[dict[str, Any]] = field(default_factory=list)
    transition_id: str = ""
    transition_reason: str = ""
    recovery_flag: str = ""

    def to_dict(self) -> dict[str, Any]:
        d = self.snap.to_dict()
        d.update(
            {
                "schema_version": SHADOW_SCHEMA_VERSION,
                "contract_version": CONTRACT_VERSION,
                "shadow_only": True,
                "enforce_denied": not enforce_enabled(),
                "observed_direction": self.observed_direction,
                "observed_phase": self.observed_phase,
                "observed_data_quality": self.observed_data_quality,
                "latest_observation_trend_valid": self.latest_observation_trend_valid,
                "last_evaluation_wall_ms": self.last_evaluation_wall_ms,
                "soft_release_hint": self.soft_release_hint,
                "operational_interrupt": self.operational_interrupt,
                "interrupt_state": self.interrupt_state,
                "interrupt_recovery_streak": self.interrupt_recovery_streak,
                "clock_gap_flag": self.clock_gap_flag,
                "streak_frozen": self.streak_frozen,
                "last_checkpoint_bar_close_ms": self.last_checkpoint_bar_close_ms,
                "last_checkpoint_input_hash": self.last_checkpoint_input_hash,
                "last_heartbeat_wall_ms": self.last_heartbeat_wall_ms,
                "last_hard_event_id": self.last_hard_event_id,
                "processed_hard_event_ids": list(self.processed_hard_event_ids)[-32:],
                "active_interrupts": dict(self.active_interrupts or {}),
                "pending_ledger_rows": list(self.pending_ledger_rows or [])[-32:],
                "transition_id": self.transition_id,
                "transition_reason": self.transition_reason,
                "recovery_flag": self.recovery_flag,
                "lock_confirm_clock": "COMPLETED_3M_BAR",
                "soft_release_clock": "COMPLETED_3M_BAR",
            }
        )
        return d

    @classmethod
    def from_dict(cls, d: dict[str, Any] | None) -> PortfolioModePersisted:
        d = d or {}
        snap = PortfolioModeSnapshot(
            portfolio_mode=str(d.get("portfolio_mode") or "RANGE"),
            capacity_same_dir=int(d.get("capacity_same_dir") or 0),
            capacity_max=int(d.get("capacity_max") or 4),
            frozen_symbols=frozenset(str(x) for x in (d.get("frozen_symbols") or [])),
            trend_valid_streak=int(d.get("trend_valid_streak") or 0),
            trend_invalid_streak=int(d.get("trend_invalid_streak") or 0),
            release_cause=str(d.get("release_cause") or ""),
            last_reason=str(d.get("last_reason") or ""),
        )
        proc = d.get("processed_hard_event_ids")
        if not isinstance(proc, list):
            proc = []
        ai = d.get("active_interrupts")
        if not isinstance(ai, dict):
            ai = {}
        pending = d.get("pending_ledger_rows")
        if not isinstance(pending, list):
            pending = []
        return cls(
            snap=snap,
            observed_direction=str(d.get("observed_direction") or ""),
            observed_phase=str(d.get("observed_phase") or ""),
            observed_data_quality=str(d.get("observed_data_quality") or "FRESH"),
            latest_observation_trend_valid=bool(d.get("latest_observation_trend_valid", True)),
            last_evaluation_wall_ms=int(d.get("last_evaluation_wall_ms") or 0),
            soft_release_hint=bool(d.get("soft_release_hint") or d.get("pending_soft_release")),
            operational_interrupt=str(d.get("operational_interrupt") or OPERATIONAL_NONE),
            interrupt_state=str(d.get("interrupt_state") or INTERRUPT_NONE),
            interrupt_recovery_streak=int(d.get("interrupt_recovery_streak") or 0),
            clock_gap_flag=str(d.get("clock_gap_flag") or ""),
            streak_frozen=bool(d.get("streak_frozen")),
            last_checkpoint_bar_close_ms=int(d.get("last_checkpoint_bar_close_ms") or 0),
            last_checkpoint_input_hash=str(d.get("last_checkpoint_input_hash") or ""),
            last_heartbeat_wall_ms=int(d.get("last_heartbeat_wall_ms") or 0),
            last_hard_event_id=str(d.get("last_hard_event_id") or ""),
            processed_hard_event_ids=[str(x) for x in proc][-32:],
            active_interrupts={str(k): dict(v) if isinstance(v, dict) else {} for k, v in ai.items()},
            pending_ledger_rows=[dict(x) for x in pending if isinstance(x, dict)][-32:],
            transition_id=str(d.get("transition_id") or ""),
            transition_reason=str(d.get("transition_reason") or ""),
            recovery_flag=str(d.get("recovery_flag") or ""),
        )


@dataclass
class ClockStepResult:
    action: str
    checkpoint_advanced: bool
    market_time_ms: int = 0
    arrival_time_ms: int = 0
    wall_time_ms: int = 0
    reason: str = ""
    state: PortfolioModePersisted | None = None


def _gap_ms(prev_close_ms: int, next_close_ms: int) -> int:
    return int(next_close_ms) - int(prev_close_ms)


def _normal_gap(gap: int) -> bool:
    if gap <= 0:
        return False
    lo = BAR_INTERVAL_MS - BAR_GAP_TOLERANCE_MS
    hi = BAR_INTERVAL_MS + BAR_GAP_TOLERANCE_MS
    return lo <= gap <= hi


class PortfolioModeClock:
    """进程内权威状态；影子 JSON 仅用于展示/审计，ENFORCE 时不得单独读文件决策。"""

    def __init__(self) -> None:
        self._lock = threading.RLock()
        self._state = PortfolioModePersisted()
        self._boot_id = _BOOT_ID
        self._loaded_paths: set[str] = set()

    def reset_for_tests(self) -> None:
        with self._lock:
            self._state = PortfolioModePersisted()
            self._loaded_paths.clear()

    def authority_snapshot(self) -> PortfolioModePersisted:
        """ENFORCE 前应使用此内存快照，而非读 shadow 文件。"""
        with self._lock:
            return self._state

    def load(self, state_dir: str | Path | None = None) -> PortfolioModePersisted:
        p = _shadow_path(state_dir)
        with self._lock:
            if not p.is_file():
                return self._state
            try:
                raw = json.loads(p.read_text(encoding="utf-8"))
                if not isinstance(raw, dict):
                    raise ValueError("not_object")
                self._state = PortfolioModePersisted.from_dict(raw)
            except Exception:
                self._state = PortfolioModePersisted()
                self._state.recovery_flag = STATE_RECOVERY_UNKNOWN
                self._state.snap.trend_valid_streak = 0
                self._state.snap.trend_invalid_streak = 0
            return self._state

    def load_once(self, state_dir: str | Path | None = None) -> PortfolioModePersisted:
        """进程启动恢复一次，避免并发 heartbeat 用旧文件覆盖内存中的新事件。"""
        key = str(_shadow_path(state_dir).resolve())
        with self._lock:
            if key in self._loaded_paths:
                return self._state
            state = self.load(state_dir)
            self._loaded_paths.add(key)
            return state

    def save(self, state_dir: str | Path | None = None) -> None:
        if not shadow_enabled():
            return
        p = _shadow_path(state_dir)
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".json.tmp")
        now = int(time.time() * 1000)
        with self._lock:
            obj = self._state.to_dict()
            obj.update(
                {
                    "written_wall_ms": now,
                    "as_of_ms": now,
                    "boot_id": self._boot_id,
                    "process_pid": os.getpid(),
                    "ttl_ms": 120_000,
                    "input_hash": self._state.last_checkpoint_input_hash,
                }
            )
            # 同一 clock 的状态快照、临时文件写入与 replace 必须串行；
            # 否则 Windows 会因多个线程共享 .tmp 报 WinError 32。
            with tmp.open("w", encoding="utf-8") as f:
                json.dump(obj, f, ensure_ascii=False, indent=2)
                f.flush()
                os.fsync(f.fileno())
            tmp.replace(p)

    def observe_regime(
        self,
        *,
        direction: str = "",
        phase: str = "",
        data_quality: str = "FRESH",
        trend_valid_now: bool = True,
        wall_ms: int | None = None,
    ) -> ClockStepResult:
        now = int(wall_ms if wall_ms is not None else time.time() * 1000)
        with self._lock:
            st = self._state
            st.observed_direction = str(direction or "")
            st.observed_phase = str(phase or "")
            st.observed_data_quality = str(data_quality or "FRESH")
            st.latest_observation_trend_valid = bool(trend_valid_now)
            st.last_evaluation_wall_ms = now
            st.soft_release_hint = not bool(trend_valid_now)
            return ClockStepResult(
                action=HEARTBEAT_OBSERVE,
                checkpoint_advanced=False,
                wall_time_ms=now,
                reason="observe_only",
                state=st,
            )

    def heartbeat_write(
        self,
        *,
        state_dir: str | Path | None = None,
        wall_ms: int | None = None,
    ) -> ClockStepResult:
        now = int(wall_ms if wall_ms is not None else time.time() * 1000)
        with self._lock:
            self._state.last_heartbeat_wall_ms = now
        self.save(state_dir)
        return ClockStepResult(
            action=HEARTBEAT_OBSERVE,
            checkpoint_advanced=False,
            wall_time_ms=now,
            reason="heartbeat_snapshot",
            state=self._state,
        )

    def on_hard_event(
        self,
        event: HardEvent,
        *,
        state_dir: str | Path | None = None,
        persist: bool = True,
    ) -> ClockStepResult:
        """硬事件独立入口：不更新 last_checkpoint_bar_close_ms，不推进 3m streak。"""
        arr = int(event.arrival_time_ms or time.time() * 1000)
        wall = int(time.time() * 1000)
        eid = str(event.event_id or "").strip() or str(uuid.uuid4())

        with self._lock:
            st = self._state
            if eid in st.processed_hard_event_ids or eid == st.last_hard_event_id:
                return ClockStepResult(
                    action=IDEMPOTENT_NOOP,
                    checkpoint_advanced=False,
                    market_time_ms=int(event.event_market_time_ms or 0),
                    arrival_time_ms=arr,
                    wall_time_ms=wall,
                    reason="hard_event_idempotent",
                    state=st,
                )

            prev_mode = st.snap.portfolio_mode
            if event.event_class == TREND_INVALIDATION_EVENT:
                hard = HardReleaseSignals(
                    btc_reversal_confirmed=event.event_subtype == INVALIDATION_BTC_REVERSAL,
                    portfolio_direction_invalid=event.event_subtype == INVALIDATION_PORTFOLIO_DIRECTION,
                    breadth_structure_broken=event.event_subtype == INVALIDATION_BREADTH,
                    data_unknown_risk_shrink=False,
                )
                st.snap = step_portfolio_mode(
                    st.snap,
                    tick=TrendTickInput(data_quality="FRESH", trend_valid=False),
                    hard=hard,
                    same_dir_symbols=(),
                )
                from engine.position_continuity.active_interrupts import sync_interrupt_aggregate

                sync_interrupt_aggregate(st)
                st.transition_reason = f"{TREND_INVALIDATION_EVENT}:{event.event_subtype}"
            elif event.event_class == RISK_INTERRUPT_EVENT:
                from engine.position_continuity.active_interrupts import activate_interrupt

                sub = str(event.event_subtype or OPERATIONAL_NONE)
                activate_interrupt(st, sub)
                st.transition_reason = f"{RISK_INTERRUPT_EVENT}:{st.operational_interrupt}"
            else:
                return ClockStepResult(
                    action=IDEMPOTENT_NOOP,
                    checkpoint_advanced=False,
                    arrival_time_ms=arr,
                    wall_time_ms=wall,
                    reason="unknown_hard_event_class",
                    state=st,
                )

            st.last_hard_event_id = eid
            st.processed_hard_event_ids = (st.processed_hard_event_ids + [eid])[-32:]
            st.transition_id = eid
            if st.snap.portfolio_mode != prev_mode:
                pass  # 硬事件不触碰 checkpoint 字段

            if persist:
                self.save(state_dir)
            return ClockStepResult(
                action=event.event_class,
                checkpoint_advanced=False,
                market_time_ms=int(event.event_market_time_ms or 0),
                arrival_time_ms=arr,
                wall_time_ms=wall,
                reason=st.transition_reason,
                state=st,
            )

    def on_completed_3m_bar(
        self,
        *,
        bar_close_ms: int,
        tick: TrendTickInput,
        same_dir_symbols: Iterable[str] = (),
        arrival_ms: int | None = None,
        state_dir: str | Path | None = None,
    ) -> ClockStepResult:
        market_ms = int(bar_close_ms or 0)
        arr = int(arrival_ms if arrival_ms is not None else time.time() * 1000)
        wall = int(time.time() * 1000)
        ih = _tick_hash(tick, same_dir_symbols)

        with self._lock:
            st = self._state

            if market_ms <= 0:
                return ClockStepResult(
                    action=IDEMPOTENT_NOOP,
                    checkpoint_advanced=False,
                    market_time_ms=market_ms,
                    arrival_time_ms=arr,
                    wall_time_ms=wall,
                    reason="invalid_bar_close_ms",
                    state=st,
                )

            if market_ms <= int(st.last_checkpoint_bar_close_ms or 0):
                return ClockStepResult(
                    action=IDEMPOTENT_NOOP,
                    checkpoint_advanced=False,
                    market_time_ms=market_ms,
                    arrival_time_ms=arr,
                    wall_time_ms=wall,
                    reason=IDEMPOTENT_NOOP,
                    state=st,
                )

            prev_cp = int(st.last_checkpoint_bar_close_ms or 0)
            if prev_cp > 0:
                gap = _gap_ms(prev_cp, market_ms)
                if not _normal_gap(gap):
                    st.clock_gap_flag = CLOCK_GAP_UNKNOWN
                    st.streak_frozen = True
                    st.snap.trend_valid_streak = 0
                    st.snap.trend_invalid_streak = 0
                    st.recovery_flag = st.recovery_flag or CLOCK_GAP_UNKNOWN
                elif st.streak_frozen and _normal_gap(gap):
                    st.streak_frozen = False
                    st.clock_gap_flag = ""

            if str(tick.data_quality or "").upper() in {"STALE", "UNKNOWN"}:
                return ClockStepResult(
                    action=IDEMPOTENT_NOOP,
                    checkpoint_advanced=False,
                    market_time_ms=market_ms,
                    arrival_time_ms=arr,
                    wall_time_ms=wall,
                    reason="stale_bar_tick",
                    state=st,
                )

            prev_mode = st.snap.portfolio_mode
            snap_before = st.snap
            st.snap = step_portfolio_mode(
                st.snap,
                tick=tick,
                hard=None,
                same_dir_symbols=same_dir_symbols,
            )
            if st.streak_frozen and st.snap.portfolio_mode != PORTFOLIO_RELEASE:
                from engine.position_continuity.trend_lifecycle import PORTFOLIO_HOLD_LOCKED

                if (
                    snap_before.portfolio_mode != PORTFOLIO_HOLD_LOCKED
                    and st.snap.portfolio_mode == PORTFOLIO_HOLD_LOCKED
                ):
                    st.snap = snap_before
                    st.snap.last_reason = "lock_blocked_clock_gap"

            st.last_checkpoint_bar_close_ms = market_ms
            st.last_checkpoint_input_hash = ih
            if st.snap.portfolio_mode != prev_mode:
                st.transition_id = str(uuid.uuid4())
                st.transition_reason = st.snap.last_reason or CHECKPOINT_ADVANCED

            if tick.trend_valid:
                st.soft_release_hint = False

            self.save(state_dir)
            return ClockStepResult(
                action=CHECKPOINT_ADVANCED,
                checkpoint_advanced=True,
                market_time_ms=market_ms,
                arrival_time_ms=arr,
                wall_time_ms=wall,
                reason=CHECKPOINT_ADVANCED,
                state=st,
            )


_CLOCK: PortfolioModeClock | None = None


def get_portfolio_mode_clock() -> PortfolioModeClock:
    global _CLOCK
    if _CLOCK is None:
        _CLOCK = PortfolioModeClock()
    return _CLOCK


def reset_portfolio_mode_clock() -> None:
    global _CLOCK
    _CLOCK = PortfolioModeClock()


def shadow_rotation_would_block(symbol: str) -> tuple[bool, str]:
    """仅影子审计：would_block=True，不执行真实拦截。"""
    if enforce_enabled():
        snap = get_portfolio_mode_clock().authority_snapshot()
    else:
        snap = get_portfolio_mode_clock().authority_snapshot()
    from engine.position_continuity.portfolio_mode_fsm import rotation_blocked_for_symbol

    blocked, why = rotation_blocked_for_symbol(symbol, snap.snap)
    if blocked:
        return True, f"shadow_would_block:{why}"
    return False, ""


def build_tick_from_portfolio_decision(dec: Any) -> TrendTickInput:
    from engine.position_continuity.trend_lifecycle import PHASE_FRESH

    if dec is None:
        return TrendTickInput(data_quality="UNKNOWN", trend_valid=False)
    regime = str(getattr(dec, "portfolio_regime", "") or getattr(dec, "regime", "") or "")
    bias = str(getattr(dec, "directional_bias", "") or "")
    eng = str(getattr(dec, "allowed_engine", "") or getattr(dec, "portfolio_engine", "") or "")
    permitted = eng == "TREND" or regime.upper().startswith("TREND")
    direction = ""
    bu = bias.upper()
    ru = regime.upper()
    if "UP" in bu or ru.endswith("UP"):
        direction = "LONG"
    elif "DOWN" in bu or ru.endswith("DOWN"):
        direction = "SHORT"
    valid = permitted and direction in {"LONG", "SHORT"}
    return TrendTickInput(
        trend_permitted=permitted,
        trend_direction=direction,
        phase=PHASE_FRESH,
        regime=regime,
        data_quality="FRESH",
        trend_valid=valid,
    )


def collect_same_dir_symbols(state_writer: Any, direction: str) -> list[str]:
    out: list[str] = []
    d = str(direction or "").upper()
    if d not in {"LONG", "SHORT"}:
        return out
    try:
        st = getattr(state_writer, "_state", None)
        exch = getattr(st, "exchange_positions", {}) or {}
        for sym, ep in exch.items():
            side = str(getattr(ep, "side", "") or "").upper()
            if side in {"BUY", "LONG"}:
                sd = "LONG"
            elif side in {"SELL", "SHORT"}:
                sd = "SHORT"
            else:
                continue
            if sd == d:
                out.append(str(sym).upper())
    except Exception:
        pass
    return sorted(set(out))


def maybe_advance_on_agent_closed_bar(
    agent: Any,
    *,
    kline: dict,
    state_writer: Any,
) -> None:
    sym = str(getattr(agent, "symbol", "") or "").upper()
    if sym != portfolio_clock_symbol():
        return
    if not shadow_enabled():
        return
    close_ms = int(kline.get("close_time", kline.get("T", 0)) or 0)
    ts_ms = int(kline.get("timestamp", kline.get("t", 0)) or 0)
    if close_ms <= 0 and ts_ms > 0:
        close_ms = ts_ms + BAR_INTERVAL_MS - 1
    try:
        from engine.orthogonal.runtime import last_portfolio_decision

        dec = last_portfolio_decision()
        tick = build_tick_from_portfolio_decision(dec)
        syms = collect_same_dir_symbols(state_writer, tick.trend_direction)
        state_dir = getattr(state_writer, "_dir", None)
        clk = get_portfolio_mode_clock()
        clk.load_once(state_dir)
        clk.on_completed_3m_bar(
            bar_close_ms=close_ms,
            tick=tick,
            same_dir_symbols=syms,
            arrival_ms=int(time.time() * 1000),
            state_dir=state_dir,
        )
    except Exception:
        pass
