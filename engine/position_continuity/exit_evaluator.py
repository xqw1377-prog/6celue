"""Single exit adjudicator for trader, agent, and recovery paths."""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any, Literal

from engine.position_continuity.contract import (
    MR_NATIVE,
    MODE_UNKNOWN,
    TREND_HOLD,
    TREND_NATIVE,
)

ExitVerdict = Literal["ALLOW", "DENY", "HOLD_UNKNOWN"]


class ExitReasonClass:
    LIQUIDATION_SAFETY = "liquidation_safety"
    ACCOUNT_EMERGENCY = "account_emergency"
    HARD_STOP = "hard_stop"
    STRUCTURAL_INVALIDATION = "structural_invalidation"
    BTC_REVERSAL_CONFIRMED = "btc_reversal_confirmed"
    PORTFOLIO_REVERSAL = "portfolio_reversal"
    MR_NATIVE_EXIT = "mr_native_exit"
    STRATEGY_EXIT = "strategy_exit"
    GHOST = "ghost"
    MAX_HOLD = "max_hold"
    TRAIL_MARKET = "trail_market"
    RANK_DROP = "rank_drop"
    VOL_DECAY = "vol_decay"
    ROTATION = "rotation"
    CAP_CULL = "cap_cull"
    TIGHTEN_STOP = "tighten_stop"
    UNKNOWN = "unknown"


_PRIORITY_MANDATORY = frozenset(
    {
        ExitReasonClass.LIQUIDATION_SAFETY,
        ExitReasonClass.ACCOUNT_EMERGENCY,
        ExitReasonClass.HARD_STOP,
        ExitReasonClass.STRUCTURAL_INVALIDATION,
        ExitReasonClass.BTC_REVERSAL_CONFIRMED,
        ExitReasonClass.PORTFOLIO_REVERSAL,
    }
)

_DISCRETIONARY_BLOCKED_ALWAYS = frozenset(
    {
        ExitReasonClass.RANK_DROP,
        ExitReasonClass.VOL_DECAY,
        ExitReasonClass.ROTATION,
        ExitReasonClass.CAP_CULL,
    }
)

_TREND_HOLD_BLOCKED = frozenset(
    {
        ExitReasonClass.GHOST,
        ExitReasonClass.MAX_HOLD,
        ExitReasonClass.TRAIL_MARKET,
        ExitReasonClass.MR_NATIVE_EXIT,
        ExitReasonClass.RANK_DROP,
        ExitReasonClass.VOL_DECAY,
        ExitReasonClass.ROTATION,
        ExitReasonClass.CAP_CULL,
    }
)


@dataclass(frozen=True)
class MarketSnapshot:
    data_quality: str = "FRESH"  # FRESH | STALE | UNKNOWN
    with_trend: bool = False
    snapshot_as_of_ms: int = 0
    snapshot_hash: str = ""
    extra: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class ExitRequest:
    exit_request_id: str
    position_contract_id: str
    requested_by: str
    requested_reason: str
    exit_reason_class: str
    is_active_close: bool = True  # False for tighten-only


@dataclass(frozen=True)
class ExitDecision:
    verdict: ExitVerdict
    decision_reason: str
    exit_reason_class: str = ""
    management_mode: str = ""


def _norm_class(rc: str) -> str:
    return str(rc or ExitReasonClass.UNKNOWN).strip().lower()


def _data_unknown(snap: MarketSnapshot) -> bool:
    q = str(snap.data_quality or "").upper().strip()
    return q in {"UNKNOWN", "STALE", ""}


def evaluate_exit(
    *,
    management_mode: str,
    request: ExitRequest,
    market: MarketSnapshot | None = None,
) -> ExitDecision:
    """Pure exit adjudication. DENY blocks active flatten only, not protective stops."""
    mode = str(management_mode or MODE_UNKNOWN).upper().strip() or MODE_UNKNOWN
    rc = _norm_class(request.exit_reason_class)
    snap = market or MarketSnapshot()

    if not request.is_active_close:
        if rc == ExitReasonClass.TIGHTEN_STOP:
            if _data_unknown(snap):
                return ExitDecision(
                    verdict="HOLD_UNKNOWN",
                    decision_reason="stale_snapshot_tighten",
                    exit_reason_class=rc,
                    management_mode=mode,
                )
            return ExitDecision(
                verdict="ALLOW",
                decision_reason="tighten_only",
                exit_reason_class=rc,
                management_mode=mode,
            )
        return ExitDecision(
            verdict="DENY",
            decision_reason="non_close_not_tighten",
            exit_reason_class=rc,
            management_mode=mode,
        )

    if rc in _PRIORITY_MANDATORY:
        if _data_unknown(snap) and rc not in {
            ExitReasonClass.LIQUIDATION_SAFETY,
            ExitReasonClass.ACCOUNT_EMERGENCY,
            ExitReasonClass.HARD_STOP,
        }:
            return ExitDecision(
                verdict="HOLD_UNKNOWN",
                decision_reason="stale_snapshot_mandatory_exit",
                exit_reason_class=rc,
                management_mode=mode,
            )
        return ExitDecision(
            verdict="ALLOW",
            decision_reason="mandatory_exit",
            exit_reason_class=rc,
            management_mode=mode,
        )

    if rc in _DISCRETIONARY_BLOCKED_ALWAYS:
        return ExitDecision(
            verdict="DENY",
            decision_reason=f"blocked_class:{rc}",
            exit_reason_class=rc,
            management_mode=mode,
        )

    if mode == TREND_HOLD:
        if rc in _TREND_HOLD_BLOCKED:
            return ExitDecision(
                verdict="DENY",
                decision_reason=f"trend_hold_blocks:{rc}",
                exit_reason_class=rc,
                management_mode=mode,
            )
        if rc in {ExitReasonClass.STRATEGY_EXIT}:
            return ExitDecision(
                verdict="DENY",
                decision_reason="trend_hold_blocks_strategy_exit",
                exit_reason_class=rc,
                management_mode=mode,
            )

    if mode == TREND_NATIVE:
        if rc in {
            ExitReasonClass.GHOST,
            ExitReasonClass.MAX_HOLD,
            ExitReasonClass.TRAIL_MARKET,
        }:
            return ExitDecision(
                verdict="DENY",
                decision_reason=f"trend_native_blocks:{rc}",
                exit_reason_class=rc,
                management_mode=mode,
            )

    if mode == MR_NATIVE:
        if rc in {
            ExitReasonClass.GHOST,
            ExitReasonClass.MAX_HOLD,
            ExitReasonClass.TRAIL_MARKET,
            ExitReasonClass.MR_NATIVE_EXIT,
            ExitReasonClass.STRATEGY_EXIT,
        }:
            if _data_unknown(snap):
                return ExitDecision(
                    verdict="HOLD_UNKNOWN",
                    decision_reason="stale_snapshot_mr_discretionary",
                    exit_reason_class=rc,
                    management_mode=mode,
                )
            return ExitDecision(
                verdict="ALLOW",
                decision_reason="mr_native_contract",
                exit_reason_class=rc,
                management_mode=mode,
            )

    if _data_unknown(snap):
        return ExitDecision(
            verdict="HOLD_UNKNOWN",
            decision_reason="stale_snapshot_discretionary",
            exit_reason_class=rc,
            management_mode=mode,
        )

    return ExitDecision(
        verdict="DENY",
        decision_reason=f"unclassified_exit:{rc}",
        exit_reason_class=rc,
        management_mode=mode,
    )
