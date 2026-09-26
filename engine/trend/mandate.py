"""TrendMandate: the only input the Trend Engine accepts from Decision v2."""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any

from engine.orthogonal.decision_engine import TREND_LIVE, DecisionV2
from engine.orthogonal.constants import SIDE_LONG, SIDE_NONE, SIDE_SHORT


@dataclass(frozen=True)
class TrendMandate:
    trend_event_id: str
    direction: str
    trend_level: str
    risk_budget_multiplier: float
    leverage_cap_multiplier: float
    max_symbols: int
    close_barrier: str
    requested_exchange_leverage: int = 0
    capital_multiplier: float = 0.0
    entry_stage_multiplier: float = 0.0
    minimum_exchange_leverage: int = 20
    required_liquidation_buffer_ratio: float = 2.0
    detected_at: float = 0.0
    as_of_ms: int = 0
    evidence_snapshot: dict[str, Any] = field(default_factory=dict)
    decision_id: str = ""
    decision_state: str = ""

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def mandate_from_decision(dec: DecisionV2 | None) -> TrendMandate | None:
    if dec is None:
        return None
    st = str(dec.state or "")
    if st not in TREND_LIVE:
        return None
    direction = str(dec.direction or "").upper()
    if direction not in {SIDE_LONG, SIDE_SHORT}:
        return None
    return TrendMandate(
        trend_event_id=str(dec.trend_event_id or ""),
        direction=direction,
        trend_level=str(dec.trend_level or "LOW").upper(),
        risk_budget_multiplier=float(dec.risk_budget_multiplier or 0.0),
        leverage_cap_multiplier=float(dec.leverage_cap_multiplier or 0.0),
        max_symbols=int(dec.max_symbols or 0),
        close_barrier=str(dec.close_barrier or "NONE"),
        requested_exchange_leverage=int(getattr(dec, "requested_exchange_leverage", 0) or 0),
        capital_multiplier=float(getattr(dec, "capital_multiplier", 0.0) or dec.risk_budget_multiplier or 0.0),
        entry_stage_multiplier=float(getattr(dec, "entry_stage_multiplier", 0.0) or 0.0),
        minimum_exchange_leverage=int(getattr(dec, "minimum_exchange_leverage", 20) or 20),
        required_liquidation_buffer_ratio=float(getattr(dec, "required_liquidation_buffer_ratio", 2.0) or 2.0),
        detected_at=float(dec.as_of_ms or 0) / 1000.0,
        as_of_ms=int(dec.as_of_ms or 0),
        evidence_snapshot=dict(dec.evidence_snapshot or {}),
        decision_id=str(dec.decision_id or ""),
        decision_state=st,
    )


def mandate_ready(
    mandate: TrendMandate | None,
    *,
    data_ready: bool = True,
    account_ready: bool = True,
    kill_switch: bool = False,
    protection_ready: bool = True,
    already_executed: bool = False,
) -> tuple[bool, str]:
    if mandate is None:
        return False, "no_mandate"
    if mandate.decision_state not in TREND_LIVE:
        return False, f"decision_state={mandate.decision_state}"
    if mandate.direction not in {SIDE_LONG, SIDE_SHORT}:
        return False, "direction_unclear"
    if str(mandate.close_barrier or "").upper() != "PASSED":
        return False, f"close_barrier={mandate.close_barrier}"
    if not mandate.trend_event_id:
        return False, "missing_event_id"
    if not data_ready:
        return False, "market_data_not_ready"
    if not account_ready:
        return False, "account_not_ready"
    if kill_switch:
        return False, "kill_switch"
    if not protection_ready:
        return False, "protection_not_ready"
    if already_executed:
        return False, "event_already_executed"
    if mandate.max_symbols <= 0 or mandate.risk_budget_multiplier <= 0:
        return False, "zero_budget"
    return True, "OK"


def decision_authorizes_trend_open(dec: DecisionV2 | None) -> bool:
    """Decision v2 has confirmed a live trend and the close barrier is flat."""
    mandate = mandate_from_decision(dec)
    ok, _ = mandate_ready(mandate)
    return ok
