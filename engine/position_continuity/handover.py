"""MR_NATIVE → TREND_HOLD explicit handover (conservative V1)."""

from __future__ import annotations

import time
from dataclasses import dataclass, field
from typing import Any

from engine.position_continuity.contract import (
    MR_NATIVE,
    MutablePositionState,
    PositionContract,
    TREND_HOLD,
)

HANDOVER_IDLE = ""
HANDOVER_PENDING = "HANDOVER_PENDING"
HANDOVER_DONE = "HANDOVER_DONE"


@dataclass
class HandoverEvidence:
    portfolio_direction: str = ""
    portfolio_regime: str = ""
    structure_valid: bool = False
    btc_reversal_confirmed: bool = False
    exchange_position_confirmed: bool = False
    protective_stop_valid: bool = False
    data_quality: str = "FRESH"
    evidence_snapshot_id: str = ""

    def fresh_ok(self) -> bool:
        q = str(self.data_quality or "").upper().strip()
        return q == "FRESH"


@dataclass
class HandoverResult:
    ok: bool
    reason: str
    new_state: MutablePositionState | None = None
    handover_reason: str = ""
    old_exit_contract: str = "MR_NATIVE"
    new_exit_contract: str = "TREND_HOLD"
    evidence_snapshot_id: str = ""
    events: list[dict[str, Any]] = field(default_factory=list)


def _aligned(contract: PositionContract, portfolio_direction: str) -> bool:
    side = str(contract.side or "").upper()
    d = str(portfolio_direction or "").upper()
    if side == "LONG" and d in {"UP", "LONG", "BULLISH", "TREND_UP"}:
        return True
    if side == "SHORT" and d in {"DOWN", "SHORT", "BEARISH", "TREND_DOWN"}:
        return True
    return False


def _direction_clear(ev: HandoverEvidence) -> bool:
    reg = str(ev.portfolio_regime or "").upper()
    if reg in {"TREND_UP", "TREND_DOWN", "MAJOR_TREND_UP", "MAJOR_TREND_DOWN"}:
        return True
    d = str(ev.portfolio_direction or "").upper()
    return d in {"UP", "DOWN", "LONG", "SHORT", "TREND_UP", "TREND_DOWN"}


def attempt_handover(
    contract: PositionContract,
    state: MutablePositionState,
    evidence: HandoverEvidence,
) -> HandoverResult:
    """Does not mutate origin_engine. Only management_mode + handover metadata."""
    if str(contract.origin_engine or "").upper() != "MR":
        return HandoverResult(False, "origin_not_mr")
    if str(state.management_mode or "").upper() != MR_NATIVE:
        if str(state.management_mode or "").upper() == TREND_HOLD:
            return HandoverResult(False, "already_trend_hold")
        return HandoverResult(False, f"mode_not_mr_native:{state.management_mode}")
    if str(state.handover_state or "").upper() == HANDOVER_DONE:
        return HandoverResult(False, "handover_already_done")

    if not evidence.fresh_ok():
        return HandoverResult(False, "evidence_stale_or_unknown")
    if not evidence.exchange_position_confirmed:
        return HandoverResult(False, "exchange_not_confirmed")
    if not evidence.protective_stop_valid:
        return HandoverResult(False, "protective_stop_invalid")
    if evidence.btc_reversal_confirmed:
        return HandoverResult(False, "btc_reversal_against_handover")
    if not evidence.structure_valid:
        return HandoverResult(False, "structure_invalid")
    if not _direction_clear(evidence):
        return HandoverResult(False, "portfolio_direction_unclear")
    if not _aligned(contract, evidence.portfolio_direction):
        return HandoverResult(False, "position_not_aligned_with_portfolio")

    now_ms = int(time.time() * 1000)
    new_state = MutablePositionState(
        management_mode=TREND_HOLD,
        current_stop=float(state.current_stop or 0.0),
        best_price=float(state.best_price or 0.0),
        best_r=float(state.best_r or 0.0),
        handover_state=HANDOVER_DONE,
        handover_as_of_ms=now_ms,
        exit_pending_reason="",
    )
    evt = {
        "type": "handover",
        "from_mode": MR_NATIVE,
        "to_mode": TREND_HOLD,
        "origin_engine": contract.origin_engine,
        "position_contract_id": contract.position_contract_id,
        "handover_reason": "mr_to_trend_hold_v1",
        "evidence_snapshot_id": evidence.evidence_snapshot_id,
        "as_of_ms": now_ms,
    }
    return HandoverResult(
        ok=True,
        reason="OK",
        new_state=new_state,
        handover_reason="mr_to_trend_hold_v1",
        evidence_snapshot_id=evidence.evidence_snapshot_id,
        events=[evt],
    )
