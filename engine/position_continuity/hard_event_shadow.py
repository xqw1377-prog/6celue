"""BTC 反转与账户风险 → on_hard_event 影子接线（不接平仓/订单/轮换 ENFORCE）。"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from engine.position_continuity.portfolio_mode_clock import (
    ACCOUNT_RISK,
    DATA_UNKNOWN_SHRINK,
    HardEvent,
    INVALIDATION_BTC_REVERSAL,
    INVALIDATION_PORTFOLIO_DIRECTION,
    LIQUIDATION_RISK,
    OPERATIONAL_NONE,
    PROTECTION_ABNORMAL,
    RISK_INTERRUPT_EVENT,
    TREND_INVALIDATION_EVENT,
    TREND_SUPPORT_EVENT,
    build_tick_from_portfolio_decision,
    get_portfolio_mode_clock,
    portfolio_clock_symbol,
    shadow_enabled as portfolio_shadow_enabled,
)
from engine.position_continuity.trend_lifecycle import (
    PORTFOLIO_BUILD,
    PORTFOLIO_HOLD_LOCKED,
    PORTFOLIO_RANGE,
    PORTFOLIO_RELEASE,
)

INTERRUPT_NONE = "NONE"
INTERRUPT_ACTIVE = "ACTIVE"
INTERRUPT_CLEAR_PENDING = "CLEAR_PENDING"

REL_OPPOSING = "OPPOSING"
REL_SUPPORTING = "SUPPORTING"
REL_NOT_APPLICABLE = "NOT_APPLICABLE"

SOURCE_BTC_REVERSAL = "btc_reversal"
SOURCE_PORTFOLIO = "portfolio_regime"
SOURCE_ACCOUNT = "account_risk"
SOURCE_PROTECTION = "protection_book"
SOURCE_POSITION_BOOK = "position_book"
SOURCE_MARKET_DATA = "market_data"

_LEDGER_LOCK = threading.Lock()
_LEDGER_WRITTEN: set[str] = set()


def hard_event_shadow_enabled() -> bool:
    return str(os.environ.get("V5_HARD_EVENT_SHADOW", "1") or "1").strip().lower() in {
        "1", "true", "yes", "y", "on",
    }


def _ledger_path(state_dir: str | Path | None) -> Path:
    if state_dir:
        return Path(state_dir) / "portfolio_hard_event_shadow.jsonl"
    return Path(os.environ.get("V5_STATE_DIR", "state_live")) / "portfolio_hard_event_shadow.jsonl"


def make_event_id(
    *,
    source: str,
    source_event_type: str,
    source_event_id: str,
    market_time_ms: int,
    affected_direction: str = "",
) -> str:
    payload = "|".join(
        [
            str(source or ""),
            str(source_event_type or ""),
            str(source_event_id or ""),
            str(int(market_time_ms or 0)),
            str(affected_direction or ""),
        ]
    )
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:32]


def _portfolio_trend_direction(clock) -> str:
    st = clock.authority_snapshot()
    d = str(st.observed_direction or "").upper()
    if d in {"LONG", "SHORT"}:
        return d
    if st.snap.portfolio_mode in {PORTFOLIO_BUILD, PORTFOLIO_HOLD_LOCKED}:
        return d
    return ""


def btc_relationship(
    current_trend_direction: str,
    event_direction: str,
) -> str:
    cur = str(current_trend_direction or "").upper()
    ev = str(event_direction or "").upper()
    if cur not in {"LONG", "SHORT"} or ev not in {"UP", "DOWN"}:
        return REL_NOT_APPLICABLE
    if ev == "DOWN":
        return REL_OPPOSING if cur == "LONG" else REL_SUPPORTING
    if ev == "UP":
        return REL_OPPOSING if cur == "SHORT" else REL_SUPPORTING
    return REL_NOT_APPLICABLE


@dataclass
class RecoveryEvidence:
    positions_book_authoritative: bool = False
    protection_ok: bool = True
    margin_ratio_safe: bool = True
    data_fresh: bool = True
    positions_snapshot_id: str = ""
    positions_sample_ms: int = 0
    protection_snapshot_id: str = ""
    protection_sample_ms: int = 0
    margin_snapshot_id: str = ""
    margin_sample_ms: int = 0
    data_snapshot_id: str = ""
    data_sample_ms: int = 0


def _recovery_tuple_for_kind(kind: str, evidence: RecoveryEvidence) -> tuple[bool, str, int]:
    from engine.position_continuity.active_interrupts import POSITION_BOOK_UNKNOWN

    k = str(kind or "")
    if k == POSITION_BOOK_UNKNOWN:
        return (
            evidence.positions_book_authoritative,
            str(evidence.positions_snapshot_id or ""),
            int(evidence.positions_sample_ms or 0),
        )
    if k in {LIQUIDATION_RISK, ACCOUNT_RISK}:
        return (
            evidence.margin_ratio_safe,
            str(evidence.margin_snapshot_id or ""),
            int(evidence.margin_sample_ms or 0),
        )
    if k == PROTECTION_ABNORMAL:
        return (
            evidence.protection_ok,
            str(evidence.protection_snapshot_id or ""),
            int(evidence.protection_sample_ms or 0),
        )
    if k == DATA_UNKNOWN_SHRINK:
        return (
            evidence.data_fresh,
            str(evidence.data_snapshot_id or ""),
            int(evidence.data_sample_ms or 0),
        )
    return (
        evidence.positions_book_authoritative
        and evidence.protection_ok
        and evidence.margin_ratio_safe
        and evidence.data_fresh,
        "",
        0,
    )


def try_interrupt_recovery(
    evidence: RecoveryEvidence,
    *,
    state_dir: str | Path | None = None,
) -> None:
    """按风险项独立恢复；须绑定不同 snapshot_id，不得同一快照读两次计数。"""
    from engine.position_continuity.active_interrupts import advance_interrupt_recovery

    clk = get_portfolio_mode_clock()
    with clk._lock:
        st = clk._state
        active = dict(getattr(st, "active_interrupts", None) or {})
        if not active:
            return
        kinds = list(active.keys())
    for kind in kinds:
        ok, sid, sms = _recovery_tuple_for_kind(kind, evidence)
        with clk._lock:
            advance_interrupt_recovery(
                clk._state,
                kind,
                evidence_ok=ok,
                snapshot_id=sid,
                sample_ms=sms,
            )
    clk.save(state_dir)


def _append_ledger(row: dict[str, Any], state_dir: str | Path | None) -> bool:
    """幂等落账；内存集合为空（重启）时仍以磁盘 event_id 去重。"""
    if not hard_event_shadow_enabled():
        return False
    eid = str(row.get("event_id") or "")
    with _LEDGER_LOCK:
        if eid and eid in _LEDGER_WRITTEN:
            return True
        p = _ledger_path(state_dir)
        p.parent.mkdir(parents=True, exist_ok=True)
        if eid and p.is_file():
            try:
                for line in p.read_text(encoding="utf-8").splitlines():
                    if not line.strip():
                        continue
                    if str(json.loads(line).get("event_id") or "") == eid:
                        _LEDGER_WRITTEN.add(eid)
                        return True
            except Exception:
                # 损坏行不能让 outbox 被误判为已送达。
                pass
        with p.open("a", encoding="utf-8") as f:
            f.write(json.dumps(row, ensure_ascii=False) + "\n")
            f.flush()
            os.fsync(f.fileno())
        if eid:
            _LEDGER_WRITTEN.add(eid)
        return True


def flush_pending_ledger(
    *,
    state_dir: str | Path | None = None,
    clock: Any | None = None,
) -> int:
    """重启/heartbeat 补写持久化 outbox，成功或磁盘已存在后才清 pending。"""
    clk = clock or get_portfolio_mode_clock()
    with clk._lock:
        pending = [dict(x) for x in (clk._state.pending_ledger_rows or [])]
    if not pending:
        return 0
    delivered: set[str] = set()
    for row in pending:
        eid = str(row.get("event_id") or "")
        try:
            if _append_ledger(row, state_dir):
                delivered.add(eid)
        except Exception:
            continue
    if not delivered:
        return 0
    with clk._lock:
        clk._state.pending_ledger_rows = [
            row
            for row in clk._state.pending_ledger_rows
            if str(row.get("event_id") or "") not in delivered
        ]
        clk.save(state_dir)
    return len(delivered)


def _emit_shadow_event(
    *,
    event_id: str,
    event_class: str,
    source: str,
    source_event_type: str,
    market_time_ms: int,
    arrival_time_ms: int,
    current_trend_direction: str,
    event_direction: str,
    relationship: str,
    state_dir: str | Path | None,
    apply_clock: bool,
    hard: HardEvent | None = None,
) -> bool:
    clk = get_portfolio_mode_clock()
    with clk._lock:
        before = clk._state
        cp_before = int(before.last_checkpoint_bar_close_ms or 0)
        vs_before = int(before.snap.trend_valid_streak or 0)
        vis_before = int(before.snap.trend_invalid_streak or 0)
        mode_before = str(before.snap.portfolio_mode or "")
        oi_before = str(before.operational_interrupt or OPERATIONAL_NONE)

        applied = False
        if apply_clock and hard is not None:
            res = clk.on_hard_event(hard, state_dir=state_dir, persist=False)
            applied = res.reason != "hard_event_idempotent"
        elif event_id and event_id not in before.processed_hard_event_ids:
            before.processed_hard_event_ids = (before.processed_hard_event_ids + [event_id])[-32:]
            before.last_hard_event_id = event_id
            applied = True

        after = clk._state
        row = {
            "event_id": event_id,
            "event_class": event_class,
            "source": source,
            "source_event_type": source_event_type,
            "market_time_ms": int(market_time_ms or 0),
            "arrival_time_ms": int(arrival_time_ms or 0),
            "current_trend_direction": current_trend_direction,
            "event_direction": event_direction,
            "relationship": relationship,
            "current_portfolio_mode": mode_before,
            "shadow_transition_before": mode_before,
            "shadow_transition_after": str(after.snap.portfolio_mode or ""),
            "operational_interrupt_before": oi_before,
            "operational_interrupt_after": str(after.operational_interrupt or OPERATIONAL_NONE),
            "active_interrupts_after": dict(getattr(after, "active_interrupts", None) or {}),
            "interrupt_state_after": str(getattr(after, "interrupt_state", INTERRUPT_NONE)),
            "checkpoint_unchanged": int(after.last_checkpoint_bar_close_ms or 0) == cp_before,
            "streak_valid_unchanged": int(after.snap.trend_valid_streak or 0) == vs_before,
            "streak_invalid_unchanged": int(after.snap.trend_invalid_streak or 0) == vis_before,
            "shadow_only": True,
            "grants_entry_permission": False,
            "requests_exit": False,
            "execution_order_id": "",
            "shadow_applied": applied,
        }
        if applied:
            pending_ids = {
                str(x.get("event_id") or "") for x in (after.pending_ledger_rows or [])
            }
            if event_id not in pending_ids:
                after.pending_ledger_rows = (after.pending_ledger_rows + [row])[-32:]
            # 事件状态与待落账行同一次原子 replace 持久化。
            clk.save(state_dir)
    if applied:
        flush_pending_ledger(state_dir=state_dir, clock=clk)
    return applied


def _handle_btc_reversal_shadow(
    *,
    state_dir: str | Path | None,
    arrival_ms: int,
) -> None:
    try:
        from engine.btc_reversal import (
            BtcReversalManager,
            DIR_DOWN,
            DIR_UP,
            ST_CFD_DOWN,
            ST_CFD_UP,
            _phase_of,
        )
    except Exception:
        return
    snap = BtcReversalManager.get().snapshot()
    phase = _phase_of(str(getattr(snap, "state", "") or ""))
    if phase != "CONFIRMED":
        return
    ev_dir = str(getattr(snap, "direction", "") or "").upper()
    if ev_dir not in {DIR_UP, DIR_DOWN}:
        return
    clk = get_portfolio_mode_clock()
    cur_dir = _portfolio_trend_direction(clk)
    rel = btc_relationship(cur_dir, ev_dir)
    market_ms = int(float(getattr(snap, "ts", 0) or 0) * 1000)
    if market_ms <= 0:
        market_ms = arrival_ms
    src_eid = f"{getattr(snap, 'state', '')}:{getattr(snap, 'event', '')}:{market_ms}"
    event_id = make_event_id(
        source=SOURCE_BTC_REVERSAL,
        source_event_type=str(getattr(snap, "event", "") or "BTC_REVERSAL"),
        source_event_id=src_eid,
        market_time_ms=market_ms,
        affected_direction=cur_dir or "RANGE",
    )
    if rel == REL_OPPOSING and cur_dir in {"LONG", "SHORT"}:
        sub = INVALIDATION_BTC_REVERSAL
        hard = HardEvent(
            event_id=event_id,
            event_class=TREND_INVALIDATION_EVENT,
            event_subtype=sub,
            event_market_time_ms=market_ms,
            arrival_time_ms=arrival_ms,
        )
        _emit_shadow_event(
            event_id=event_id,
            event_class=TREND_INVALIDATION_EVENT,
            source=SOURCE_BTC_REVERSAL,
            source_event_type=sub,
            market_time_ms=market_ms,
            arrival_time_ms=arrival_ms,
            current_trend_direction=cur_dir,
            event_direction=ev_dir,
            relationship=rel,
            state_dir=state_dir,
            apply_clock=True,
            hard=hard,
        )
    elif rel == REL_SUPPORTING:
        _emit_shadow_event(
            event_id=event_id,
            event_class=TREND_SUPPORT_EVENT,
            source=SOURCE_BTC_REVERSAL,
            source_event_type="btc_confirmed_support",
            market_time_ms=market_ms,
            arrival_time_ms=arrival_ms,
            current_trend_direction=cur_dir,
            event_direction=ev_dir,
            relationship=rel,
            state_dir=state_dir,
            apply_clock=False,
            hard=None,
        )
    else:
        _emit_shadow_event(
            event_id=event_id,
            event_class=TREND_SUPPORT_EVENT,
            source=SOURCE_BTC_REVERSAL,
            source_event_type="btc_confirmed_not_applicable",
            market_time_ms=market_ms,
            arrival_time_ms=arrival_ms,
            current_trend_direction=cur_dir or "RANGE",
            event_direction=ev_dir,
            relationship=REL_NOT_APPLICABLE,
            state_dir=state_dir,
            apply_clock=False,
            hard=None,
        )


def _handle_portfolio_direction_shadow(
    *,
    state_dir: str | Path | None,
    arrival_ms: int,
) -> None:
    try:
        from engine.orthogonal.runtime import last_portfolio_decision
    except Exception:
        return
    dec = last_portfolio_decision()
    tick = build_tick_from_portfolio_decision(dec)
    clk = get_portfolio_mode_clock()
    st = clk.authority_snapshot()
    if st.snap.portfolio_mode not in {PORTFOLIO_BUILD, PORTFOLIO_HOLD_LOCKED}:
        return
    if tick.trend_valid:
        return
    cur = _portfolio_trend_direction(clk) or str(tick.trend_direction or "")
    market_ms = arrival_ms
    src_eid = f"portfolio_invalid:{getattr(dec, 'portfolio_regime', '')}:{getattr(dec, 'directional_bias', '')}"
    event_id = make_event_id(
        source=SOURCE_PORTFOLIO,
        source_event_type=INVALIDATION_PORTFOLIO_DIRECTION,
        source_event_id=src_eid,
        market_time_ms=market_ms,
        affected_direction=cur,
    )
    hard = HardEvent(
        event_id=event_id,
        event_class=TREND_INVALIDATION_EVENT,
        event_subtype=INVALIDATION_PORTFOLIO_DIRECTION,
        event_market_time_ms=market_ms,
        arrival_time_ms=arrival_ms,
    )
    _emit_shadow_event(
        event_id=event_id,
        event_class=TREND_INVALIDATION_EVENT,
        source=SOURCE_PORTFOLIO,
        source_event_type=INVALIDATION_PORTFOLIO_DIRECTION,
        market_time_ms=market_ms,
        arrival_time_ms=arrival_ms,
        current_trend_direction=cur,
        event_direction="",
        relationship=REL_OPPOSING if cur in {"LONG", "SHORT"} else REL_NOT_APPLICABLE,
        state_dir=state_dir,
        apply_clock=True,
        hard=hard,
    )


def _emit_risk_interrupt(
    *,
    subtype: str,
    source: str,
    source_event_type: str,
    source_event_id: str,
    market_time_ms: int,
    arrival_ms: int,
    state_dir: str | Path | None,
) -> None:
    clk = get_portfolio_mode_clock()
    cur = _portfolio_trend_direction(clk)
    event_id = make_event_id(
        source=source,
        source_event_type=source_event_type,
        source_event_id=source_event_id,
        market_time_ms=market_time_ms,
        affected_direction=cur or "RANGE",
    )
    hard = HardEvent(
        event_id=event_id,
        event_class=RISK_INTERRUPT_EVENT,
        event_subtype=subtype,
        event_market_time_ms=market_time_ms,
        arrival_time_ms=arrival_ms,
    )
    _emit_shadow_event(
        event_id=event_id,
        event_class=RISK_INTERRUPT_EVENT,
        source=source,
        source_event_type=source_event_type,
        market_time_ms=market_time_ms,
        arrival_time_ms=arrival_ms,
        current_trend_direction=cur or "RANGE",
        event_direction="",
        relationship=REL_NOT_APPLICABLE,
        state_dir=state_dir,
        apply_clock=True,
        hard=hard,
    )


def _build_recovery_evidence(
    *,
    state_writer: Any,
    account_info: dict | None,
    protection_lost: bool,
    protection_book_unknown: bool,
    market_data_stale: bool,
    protection_snapshot_id: str,
    arrival_ms: int,
) -> RecoveryEvidence:
    from engine.live.position_caps import positions_book_unknown

    pos_unknown = positions_book_unknown(state_writer)
    pos_sid = ""
    try:
        book = getattr(state_writer, "_state", None)
        pos_ts = int(getattr(book, "positions_as_of_ms", 0) or 0) if book else 0
        if pos_ts <= 0:
            pos_ts = arrival_ms
        pos_sid = f"pos:{pos_ts}:{'U' if pos_unknown else 'A'}"
    except Exception:
        pos_sid = f"pos:{arrival_ms}:{'U' if pos_unknown else 'A'}"

    info = account_info if isinstance(account_info, dict) else {}
    has_margin = any(
        k in info for k in ("totalMaintMargin", "totalMarginBalance", "totalWalletBalance")
    )
    margin_safe = False
    margin_sid = f"margin:missing:{arrival_ms}"
    if has_margin:
        try:
            maint = float(info.get("totalMaintMargin", 0) or 0)
            margin_bal = float(info.get("totalMarginBalance", 0) or info.get("totalWalletBalance", 0) or 1)
            thr = float(os.environ.get("V5_SHADOW_LIQUIDATION_MARGIN_RATIO", "0.85") or 0.85)
            ratio = maint / max(margin_bal, 1e-9)
            margin_safe = ratio < thr
            wallet = info.get("totalWalletBalance", 0)
            margin_sid = f"margin:{wallet}:{maint:.6f}:{margin_bal:.6f}"
        except Exception:
            margin_safe = False
            margin_sid = f"margin:invalid:{arrival_ms}"

    prot_ok = not protection_lost and not protection_book_unknown
    prot_sid = protection_snapshot_id or f"prot:{arrival_ms}:{'ok' if prot_ok else 'bad'}"

    data_sid = f"data:{arrival_ms}:{'stale' if market_data_stale else 'fresh'}"

    return RecoveryEvidence(
        positions_book_authoritative=not pos_unknown,
        protection_ok=prot_ok,
        margin_ratio_safe=margin_safe,
        data_fresh=not market_data_stale,
        positions_snapshot_id=pos_sid,
        positions_sample_ms=arrival_ms,
        protection_snapshot_id=prot_sid,
        protection_sample_ms=arrival_ms,
        margin_snapshot_id=margin_sid,
        margin_sample_ms=arrival_ms,
        data_snapshot_id=data_sid,
        data_sample_ms=arrival_ms,
    )


def tick_hard_event_shadow(
    *,
    state_writer: Any,
    now_ts: float,
    account_info: dict | None = None,
    protection_lost: bool = False,
    protection_book_unknown: bool = False,
    market_data_stale: bool = False,
    protection_gaps: list | None = None,
) -> None:
    """Heartbeat 影子接线：不触平仓/订单/轮换 ENFORCE。"""
    if not hard_event_shadow_enabled() or not portfolio_shadow_enabled():
        return
    state_dir = getattr(state_writer, "_dir", None)
    arrival_ms = int(float(now_ts or time.time()) * 1000)
    clk = get_portfolio_mode_clock()
    clk.load_once(state_dir)
    flush_pending_ledger(state_dir=state_dir, clock=clk)

    _handle_btc_reversal_shadow(state_dir=state_dir, arrival_ms=arrival_ms)
    _handle_portfolio_direction_shadow(state_dir=state_dir, arrival_ms=arrival_ms)

    try:
        from engine.live.position_caps import positions_book_unknown

        if positions_book_unknown(state_writer):
            _emit_risk_interrupt(
                subtype="POSITION_BOOK_UNKNOWN",
                source=SOURCE_POSITION_BOOK,
                source_event_type="POSITIONS_UNKNOWN",
                source_event_id="positions_book",
                market_time_ms=arrival_ms,
                arrival_ms=arrival_ms,
                state_dir=state_dir,
            )
    except Exception:
        pass

    from engine.position_continuity.protection_risk import merge_protection_gaps

    gaps = merge_protection_gaps(protection_gaps)
    protection_lost = bool(gaps) or bool(protection_lost)
    protection_snapshot_id = ""
    if gaps:
        parts = sorted(f"{g.symbol}:{g.side}" for g in gaps)
        protection_snapshot_id = "prot_gaps:" + "|".join(parts)
        for g in gaps:
            _emit_risk_interrupt(
                subtype=PROTECTION_ABNORMAL,
                source=SOURCE_PROTECTION,
                source_event_type=str(g.reason or "MISSING_STOP"),
                source_event_id=f"{g.symbol}:{g.side}",
                market_time_ms=arrival_ms,
                arrival_ms=arrival_ms,
                state_dir=state_dir,
            )
    elif protection_book_unknown:
        _emit_risk_interrupt(
            subtype=PROTECTION_ABNORMAL,
            source=SOURCE_PROTECTION,
            source_event_type="PROTECTION_UNKNOWN",
            source_event_id="protection:book_unknown",
            market_time_ms=arrival_ms,
            arrival_ms=arrival_ms,
            state_dir=state_dir,
        )
    elif protection_lost:
        _emit_risk_interrupt(
            subtype=PROTECTION_ABNORMAL,
            source=SOURCE_PROTECTION,
            source_event_type="PROTECTION_LOST",
            source_event_id="protection:aggregate_lost",
            market_time_ms=arrival_ms,
            arrival_ms=arrival_ms,
            state_dir=state_dir,
        )

    if market_data_stale:
        _emit_risk_interrupt(
            subtype=DATA_UNKNOWN_SHRINK,
            source=SOURCE_MARKET_DATA,
            source_event_type="DATA_STALE",
            source_event_id="feed",
            market_time_ms=arrival_ms,
            arrival_ms=arrival_ms,
            state_dir=state_dir,
        )

    info = account_info if isinstance(account_info, dict) else {}
    try:
        maint = float(info.get("totalMaintMargin", 0) or 0)
        margin_bal = float(info.get("totalMarginBalance", 0) or info.get("totalWalletBalance", 0) or 1)
        ratio = maint / max(margin_bal, 1e-9)
        thr = float(os.environ.get("V5_SHADOW_LIQUIDATION_MARGIN_RATIO", "0.85") or 0.85)
        if ratio >= thr:
            _emit_risk_interrupt(
                subtype=LIQUIDATION_RISK,
                source=SOURCE_ACCOUNT,
                source_event_type="margin_ratio_high",
                source_event_id=f"{ratio:.4f}",
                market_time_ms=arrival_ms,
                arrival_ms=arrival_ms,
                state_dir=state_dir,
            )
    except Exception:
        pass

    try:
        ev = _build_recovery_evidence(
            state_writer=state_writer,
            account_info=account_info,
            protection_lost=protection_lost,
            protection_book_unknown=protection_book_unknown,
            market_data_stale=market_data_stale,
            protection_snapshot_id=protection_snapshot_id,
            arrival_ms=arrival_ms,
        )
        try_interrupt_recovery(ev, state_dir=state_dir)
    except Exception:
        pass


def flush_protection_risk_shadow(
    *,
    state_writer: Any,
    now_ts: float,
    account_info: dict | None = None,
    protection_book_unknown: bool = False,
    market_data_stale: bool = False,
) -> None:
    """Heartbeat 末段：消费逐 symbol 保护缺口队列并推进独立恢复（影子路径）。"""
    if not hard_event_shadow_enabled() or not portfolio_shadow_enabled():
        return
    state_dir = getattr(state_writer, "_dir", None)
    arrival_ms = int(float(now_ts or time.time()) * 1000)
    from engine.position_continuity.protection_risk import merge_protection_gaps

    gaps = merge_protection_gaps(None)
    protection_snapshot_id = ""
    if gaps:
        parts = sorted(f"{g.symbol}:{g.side}" for g in gaps)
        protection_snapshot_id = "prot_gaps:" + "|".join(parts)
        for g in gaps:
            _emit_risk_interrupt(
                subtype=PROTECTION_ABNORMAL,
                source=SOURCE_PROTECTION,
                source_event_type=str(g.reason or "MISSING_STOP"),
                source_event_id=f"{g.symbol}:{g.side}",
                market_time_ms=arrival_ms,
                arrival_ms=arrival_ms,
                state_dir=state_dir,
            )
    try:
        ev = _build_recovery_evidence(
            state_writer=state_writer,
            account_info=account_info,
            protection_lost=bool(gaps),
            protection_book_unknown=protection_book_unknown,
            market_data_stale=market_data_stale,
            protection_snapshot_id=protection_snapshot_id,
            arrival_ms=arrival_ms,
        )
        try_interrupt_recovery(ev, state_dir=state_dir)
    except Exception:
        pass
