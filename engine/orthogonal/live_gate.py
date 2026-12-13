"""Live consumption of OrthogonalPermission. Fail-closed on exception when ENFORCE=1."""
from __future__ import annotations

from typing import Any

from engine.orthogonal.constants import (
    ENGINE_MR,
    ENGINE_NONE,
    ENGINE_TREND,
    ENTRY_BLOCKED,
    ENTRY_FAST_PROBE,
    ENTRY_MR_EDGE,
    ENTRY_NORMAL,
    GATE_BLOCK,
    GATE_UNKNOWN,
    REASON_BTC_DATA_UNKNOWN,
    REASON_BREADTH_DETERIORATING,
    REASON_CURRENT_DIRECTION_CONFLICT,
    REASON_POSITION_PROVENANCE_UNKNOWN,
    REASON_BREADTH_COVERAGE_INSUFFICIENT,
    REASON_STARTUP_WARMUP_INCOMPLETE,
    REASON_BAR_GAP_IN_REQUIRED_WINDOW,
    SIDE_NONE,
    enforce_enabled,
)
from engine.exit_guards import hold_with_trend
from engine.orthogonal.permission import OrthogonalPermission


def evaluate_new_open(
    perm: OrthogonalPermission | None,
    *,
    engine: str,
    side: str,
    is_add: bool = False,
) -> tuple[bool, str]:
    """Gate a NEW open. Caller must fail-closed if this raises and ENFORCE=1."""
    src = str(engine or "").upper().strip()
    want = str(side or "").upper().strip()
    if perm is None:
        return False, "Orthogonal_Unavailable"
    try:
        from engine.engine_handover import evaluate_open_overlay
        ok_h, why_h = evaluate_open_overlay(engine=src, side=want)
        if not ok_h:
            return False, why_h
    except Exception:
        return False, "Handover_Exception"
    reasons = set(perm.reason_codes or ())
    gate = str(getattr(perm, "current_entry_gate", "") or "")
    if REASON_STARTUP_WARMUP_INCOMPLETE in reasons:
        return False, "Orthogonal_STARTUP_WARMUP_INCOMPLETE"
    if REASON_BREADTH_COVERAGE_INSUFFICIENT in reasons or REASON_BAR_GAP_IN_REQUIRED_WINDOW in reasons:
        return False, "Orthogonal_BREADTH_COVERAGE_INSUFFICIENT"
    if REASON_BTC_DATA_UNKNOWN in reasons or gate == GATE_UNKNOWN:
        return False, "Orthogonal_BTC_DATA_UNKNOWN"
    # GATE_BLOCK / current_not_stable vetoes TREND *chase while the book is MR*.
    # When the portfolio already granted TREND, do not empty the 4 with-trend
    # slots just because 4h is not "stable for NORMAL size".
    if gate == GATE_BLOCK and src == ENGINE_TREND:
        pe = str(getattr(perm, "allowed_engine", "") or "").upper()
        if pe != ENGINE_TREND:
            return False, "Orthogonal_ENTRY_GATE"
    if REASON_BREADTH_DETERIORATING in reasons:
        return False, "Orthogonal_BREADTH_DETERIORATING"
    handover_trend = False
    if src == ENGINE_TREND:
        try:
            from engine.engine_handover import (
                EngineHandoverManager,
                reversal_is_confirmed,
                trend_entry_eligible,
            )
            ho = EngineHandoverManager.get().snapshot()
            handover_trend = bool(reversal_is_confirmed(ho) and trend_entry_eligible(want, ho))
        except Exception:
            handover_trend = False
    if perm.entry_mode == ENTRY_BLOCKED and not handover_trend:
        return False, "Orthogonal_BLOCKED"
    if perm.allowed_engine == ENGINE_NONE and not handover_trend:
        return False, "Orthogonal_NONE"
    if src == ENGINE_MR:
        if perm.allowed_engine != ENGINE_MR:
            return False, f"Orthogonal_Engine:{perm.allowed_engine}"
        if perm.entry_mode not in {ENTRY_MR_EDGE, ENTRY_NORMAL}:
            return False, f"Orthogonal_Entry:{perm.entry_mode}"
        if want and perm.allowed_direction not in {SIDE_NONE, want, ""}:
            return False, f"Orthogonal_Dir:{perm.allowed_direction}"
    elif src == ENGINE_TREND:
        try:
            from engine.orthogonal.runtime import last_decision_v2
            dv = last_decision_v2()
            if dv is not None and (
                str(getattr(dv, "state", "") or "") == "TREND_SWITCH_CLOSING"
                or bool(getattr(dv, "barrier_required", lambda: False)())
            ):
                return False, "Orthogonal_CloseBarrier"
        except Exception:
            return False, "Orthogonal_CloseBarrier"
        if not handover_trend:
            if perm.allowed_engine != ENGINE_TREND:
                return False, f"Orthogonal_Engine:{perm.allowed_engine}"
            if perm.allowed_direction != want:
                return False, f"Orthogonal_Dir:{perm.allowed_direction}"
            if perm.entry_mode not in {ENTRY_NORMAL, ENTRY_FAST_PROBE}:
                return False, f"Orthogonal_Entry:{perm.entry_mode}"
    else:
        return False, f"Orthogonal_EngineSrc:{src or 'NA'}"
    if is_add and not perm.allow_add:
        return False, "Orthogonal_NoAdd"
    return True, "OK"


def existing_position_action(
    perm: OrthogonalPermission | None,
    *,
    has_position: bool,
    side: str = "",
) -> dict[str, Any] | None:
    """Apply directive to existing positions only. UNKNOWN does not flatten.

    With-lean lots (opened along the active up/down tape) do not take
    MIXED/FAST flicker EXIT. Breadth and RANGE do not flatten either side.
    A failed fast probe still exits. Hard stops and trails are not this path.
    BTC confirmed reverse against the lot still flattens through the reversal
    managers, not this overlay.
    """
    if not has_position or perm is None:
        return None
    reasons = set(perm.reason_codes or ())
    unknown = (
        ("coin_unknown_block_new" in reasons)
        or ("breadth_unknown_block_new" in reasons)
        or (REASON_BTC_DATA_UNKNOWN in reasons)
        or (REASON_POSITION_PROVENANCE_UNKNOWN in reasons)
    )
    d = str(perm.position_directive or "HOLD").upper()
    if d == "HOLD":
        return None
    if d == "PROTECT":
        return {"directive": "PROTECT", "close_ratio": 0.0, "flatten": False, "reason": "protect"}
    if unknown and d in {"REDUCE", "EXIT"}:
        # Do not flatten just because UNKNOWN.
        return {"directive": "PROTECT", "close_ratio": 0.0, "flatten": False, "reason": "unknown_no_flatten"}
    if d in {"REDUCE", "EXIT"} and hold_with_trend(side):
        return None
    if d == "REDUCE":
        return {"directive": "REDUCE", "close_ratio": 0.5, "flatten": False, "reason": "reduce"}
    if d == "EXIT":
        # Breadth, RANGE, and a latched fast-reverse EXIT must not flatten.
        # Those bars carry mr/range/breadth reasons and no probe-fail code.
        # Long and short use the same gate. A rejected fast probe still exits.
        if "fast_probe_rejected_exit" not in reasons:
            return {
                "directive": "PROTECT",
                "close_ratio": 0.0,
                "flatten": False,
                "reason": "breadth_range_no_flatten",
            }
        return {"directive": "EXIT", "close_ratio": 1.0, "flatten": True, "reason": "exit"}
    return None


def consume_or_fail_closed(
    perm: OrthogonalPermission | None,
    *,
    engine: str,
    side: str,
    is_add: bool = False,
) -> tuple[bool, str]:
    if not enforce_enabled():
        return True, "enforce_off"
    try:
        return evaluate_new_open(perm, engine=engine, side=side, is_add=is_add)
    except Exception:
        return False, "Orthogonal_Exception"
