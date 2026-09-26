"""多风险独立中断：一项恢复只清该项，聚合 operational_interrupt / interrupt_state。"""

from __future__ import annotations

import os
from typing import Any

from engine.position_continuity.portfolio_mode_clock import (
    ACCOUNT_RISK,
    DATA_UNKNOWN_SHRINK,
    INTERRUPT_ACTIVE,
    INTERRUPT_CLEAR_PENDING,
    INTERRUPT_NONE,
    LIQUIDATION_RISK,
    OPERATIONAL_NONE,
    PROTECTION_ABNORMAL,
)

POSITION_BOOK_UNKNOWN = "POSITION_BOOK_UNKNOWN"

INTERRUPT_KINDS = frozenset(
    {
        POSITION_BOOK_UNKNOWN,
        LIQUIDATION_RISK,
        ACCOUNT_RISK,
        PROTECTION_ABNORMAL,
        DATA_UNKNOWN_SHRINK,
    }
)


def normalize_interrupt_kind(subtype: str) -> str:
    sub = str(subtype or "").strip()
    if sub == ACCOUNT_RISK:
        return LIQUIDATION_RISK
    if sub in INTERRUPT_KINDS:
        return sub
    return sub or ACCOUNT_RISK


def _empty_rec(kind: str) -> dict[str, Any]:
    return {
        "kind": kind,
        "state": INTERRUPT_ACTIVE,
        "recovery_streak": 0,
        "last_recovery_snapshot_id": "",
        "last_recovery_sample_ms": 0,
    }


def activate_interrupt(st: Any, kind: str) -> None:
    k = normalize_interrupt_kind(kind)
    active = dict(getattr(st, "active_interrupts", None) or {})
    rec = active.get(k) or _empty_rec(k)
    rec["state"] = INTERRUPT_ACTIVE
    rec["recovery_streak"] = 0
    rec["last_recovery_snapshot_id"] = ""
    rec["last_recovery_sample_ms"] = 0
    active[k] = rec
    st.active_interrupts = active
    sync_interrupt_aggregate(st)


def sync_interrupt_aggregate(st: Any) -> None:
    active = dict(getattr(st, "active_interrupts", None) or {})
    if not active:
        st.operational_interrupt = OPERATIONAL_NONE
        st.interrupt_state = INTERRUPT_NONE
        st.interrupt_recovery_streak = 0
        return
    kinds = sorted(active.keys())
    st.operational_interrupt = kinds[0] if len(kinds) == 1 else ",".join(kinds)
    states = {str(v.get("state") or INTERRUPT_ACTIVE) for v in active.values()}
    if INTERRUPT_ACTIVE in states:
        st.interrupt_state = INTERRUPT_ACTIVE
    elif INTERRUPT_CLEAR_PENDING in states:
        st.interrupt_state = INTERRUPT_CLEAR_PENDING
    else:
        st.interrupt_state = INTERRUPT_NONE
    st.interrupt_recovery_streak = max(int(v.get("recovery_streak") or 0) for v in active.values())


def recovery_confirm_needed() -> int:
    return max(2, int(os.environ.get("V5_INTERRUPT_RECOVERY_CONFIRM", "2") or 2))


def clear_interrupt_kind(st: Any, kind: str) -> None:
    k = normalize_interrupt_kind(kind)
    active = dict(getattr(st, "active_interrupts", None) or {})
    active.pop(k, None)
    st.active_interrupts = active
    sync_interrupt_aggregate(st)


def advance_interrupt_recovery(
    st: Any,
    kind: str,
    *,
    evidence_ok: bool,
    snapshot_id: str,
    sample_ms: int,
) -> None:
    """相同 snapshot_id 重复观测不增加恢复计数；风险再现则重置该项。"""
    k = normalize_interrupt_kind(kind)
    active = dict(getattr(st, "active_interrupts", None) or {})
    if k not in active:
        return
    rec = dict(active[k])
    if not evidence_ok:
        rec["state"] = INTERRUPT_ACTIVE
        rec["recovery_streak"] = 0
        rec["last_recovery_snapshot_id"] = ""
        rec["last_recovery_sample_ms"] = 0
        active[k] = rec
        st.active_interrupts = active
        sync_interrupt_aggregate(st)
        return

    sid = str(snapshot_id or "").strip()
    last_sid = str(rec.get("last_recovery_snapshot_id") or "").strip()
    if sid and sid == last_sid:
        sync_interrupt_aggregate(st)
        return

    state = str(rec.get("state") or INTERRUPT_ACTIVE)
    if state == INTERRUPT_ACTIVE:
        rec["state"] = INTERRUPT_CLEAR_PENDING
        rec["recovery_streak"] = 1
    elif state == INTERRUPT_CLEAR_PENDING:
        rec["recovery_streak"] = int(rec.get("recovery_streak") or 0) + 1
    if sid:
        rec["last_recovery_snapshot_id"] = sid
    if sample_ms > 0:
        rec["last_recovery_sample_ms"] = int(sample_ms)

    need = recovery_confirm_needed()
    if int(rec.get("recovery_streak") or 0) >= need:
        active.pop(k, None)
    else:
        active[k] = rec
    st.active_interrupts = active
    sync_interrupt_aggregate(st)
