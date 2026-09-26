"""Trend protection replace: confirm new coverage before cancelling old.

Cancel-then-place leaves a naked window. This module is the only allowed
replace sequence for TREND adds.
"""
from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class ProtectionReplacePlan:
    reserve_extra_slots: int
    place_qty: float
    cancel_old_after_ack: bool
    fail_closed_if_no_slot: bool


def plan_protection_replace(*, old_qty: float, new_qty: float, has_old_stop: bool) -> ProtectionReplacePlan:
    old_q = max(0.0, float(old_qty or 0.0))
    new_q = max(0.0, float(new_qty or 0.0))
    if new_q <= 1e-12:
        return ProtectionReplacePlan(0, 0.0, False, True)
    extra = 1 if has_old_stop else 0
    return ProtectionReplacePlan(
        reserve_extra_slots=extra,
        place_qty=new_q,
        cancel_old_after_ack=bool(has_old_stop),
        fail_closed_if_no_slot=True,
    )


def next_protection_action(step: str, *, new_acked: bool, reserved: bool) -> str:
    """Allowed actions: RESERVE, PLACE_NEW, CANCEL_OLD, ABORT_KEEP_OLD."""
    s = str(step or "").upper()
    if s == "START":
        return "RESERVE"
    if s == "RESERVE":
        return "PLACE_NEW" if reserved else "ABORT_KEEP_OLD"
    if s == "PLACE_NEW":
        return "CANCEL_OLD" if new_acked else "ABORT_KEEP_OLD"
    if s == "CANCEL_OLD":
        return "DONE"
    return "ABORT_KEEP_OLD"


def is_naked_sequence(actions: list[str]) -> bool:
    """True if old stop is cancelled before the replacement ACK."""
    seen_cancel = False
    seen_ack = False
    for a in actions:
        u = str(a).upper()
        if u in {"NEW_ACK", "PLACE_NEW_ACK"}:
            seen_ack = True
        if u in {"CANCEL_OLD", "CANCEL_THEN_PLACE"}:
            if not seen_ack:
                return True
            seen_cancel = True
        _ = seen_cancel
    return False
