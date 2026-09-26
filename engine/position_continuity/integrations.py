"""Map live trader events to continuity exit classes + shadow hook."""

from __future__ import annotations

from typing import Any

from engine.position_continuity.contract import (
    MR_NATIVE,
    MODE_UNKNOWN,
    TREND_HOLD,
    TREND_NATIVE,
    bind_open_lot,
    initial_management_mode,
)
from engine.position_continuity.exit_evaluator import ExitReasonClass, MarketSnapshot
from engine.position_continuity.shadow import audit_exit_request, continuity_blocks_active_close


def event_type_to_exit_class(event_type: Any) -> str:
    ev = str(getattr(event_type, "value", event_type) or "").upper()
    if "MARGIN" in ev or "LIQUIDATION" in ev:
        return ExitReasonClass.LIQUIDATION_SAFETY
    if ev in {"CLOSE_STOP", "CLOSE_STOP_LOSS"}:
        return ExitReasonClass.HARD_STOP
    if "TIMEOUT" in ev or "MAX_HOLD" in ev:
        return ExitReasonClass.MAX_HOLD
    if "TRAIL" in ev:
        return ExitReasonClass.TRAIL_MARKET
    if "GHOST" in ev:
        return ExitReasonClass.GHOST
    if "TREND" in ev and "INVALID" in ev:
        return ExitReasonClass.STRUCTURAL_INVALIDATION
    if "BTC" in ev and "REV" in ev:
        return ExitReasonClass.BTC_REVERSAL_CONFIRMED
    return ExitReasonClass.STRATEGY_EXIT


def management_mode_for_position(pos: Any) -> str:
    if pos is None:
        return MODE_UNKNOWN
    mm = str(getattr(pos, "management_mode", "") or "").upper().strip()
    if mm:
        return mm
    src = str(getattr(pos, "engine_source", "") or getattr(pos, "origin_engine", "") or "").upper()
    if src == "TREND":
        return TREND_NATIVE
    if src == "MR":
        return MR_NATIVE
    return initial_management_mode(src)


def stamp_continuity_on_open(
    pos: Any,
    *,
    symbol: str,
    side: str,
    origin_engine: str,
    entry_price: float,
    stop_price: float,
    entry_regime: str = "",
    risk_usd: float = 0.0,
    signal_id: str = "",
    intent_id: str = "",
) -> None:
    if pos is None:
        return
    existing = str(getattr(pos, "position_contract_id", "") or "").strip()
    rec = bind_open_lot(
        symbol=symbol,
        side=side,
        origin_engine=origin_engine,
        entry_price=entry_price,
        stop_price=stop_price,
        risk_usd=risk_usd,
        entry_regime=entry_regime,
        signal_id=signal_id,
        intent_id=intent_id,
        existing_contract_id=existing,
    )
    pos.position_contract_id = rec.contract.position_contract_id
    pos.origin_engine = rec.contract.origin_engine
    pos.management_mode = rec.state.management_mode
    pos.entry_regime_at_open = rec.contract.entry_regime
    pos.initial_invalidation_price = rec.contract.initial_invalidation_price


def shadow_audit_trader_close(
    pos: Any,
    *,
    event_type: Any,
    requested_reason: str,
    data_quality: str = "FRESH",
    symbol: str = "",
) -> tuple[bool, str, dict[str, Any]]:
    """Returns (proceed, reason, audit row). ENFORCE=1 才可能阻断主动退出。"""
    if pos is None:
        return True, "no_position", {}
    side = str(getattr(getattr(pos, "side", None), "value", getattr(pos, "side", "")) or "")
    decision, row = audit_exit_request(
        management_mode=management_mode_for_position(pos),
        position_contract_id=str(getattr(pos, "position_contract_id", "") or ""),
        requested_by="trader",
        requested_reason=requested_reason,
        exit_reason_class=event_type_to_exit_class(event_type),
        market=MarketSnapshot(data_quality=data_quality),
        is_active_close=True,
        symbol=symbol,
        side=side,
        position_lifecycle_id=str(
            getattr(pos, "position_lifecycle_id", "")
            or getattr(pos, "position_contract_id", "")
            or ""
        ),
        requested_qty=abs(float(getattr(pos, "position_qty", 0.0) or 0.0)),
    )
    if continuity_blocks_active_close(decision):
        return False, decision.decision_reason, row
    return True, decision.decision_reason, row
