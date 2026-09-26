"""P3.10 first-event path after a frozen PROBE. Reuses P3.4 observation windows."""
from __future__ import annotations

from typing import Any

from engine.three_early_shadow.p34_outcomes import evaluate_candidate_outcome

VALID_SPACE_FIRST = "VALID_SPACE_BEFORE_INVALIDATION"
INVALIDATION_FIRST = "INVALIDATION_BEFORE_VALID_SPACE"
MIXED_OR_SMALL = "MIXED_OR_SMALL"
NOT_EVALUATED = "NOT_EVALUATED"


def classify_first_event(
    *,
    mfe_pct: float | None,
    invalidation_ms: int | None,
    invalidation_before_mfe: bool | None,
    valid_space_pct: float,
) -> str:
    if mfe_pct is None:
        return NOT_EVALUATED
    space_ok = mfe_pct >= valid_space_pct * 100.0
    if invalidation_ms is None and space_ok:
        return VALID_SPACE_FIRST
    if invalidation_ms is not None and not space_ok:
        return INVALIDATION_FIRST
    if invalidation_before_mfe is True:
        return INVALIDATION_FIRST
    if invalidation_before_mfe is False and space_ok:
        return VALID_SPACE_FIRST
    return MIXED_OR_SMALL


def path_after_probe(
    *,
    probe: dict[str, Any],
    entry_price: float | None,
    btc_rows,
    horizon_ms: int,
    first_segment_ms: int,
    valid_space_pct: float,
    fee_pct: float = 0.0004,
) -> dict[str, Any]:
    if not probe or entry_price is None or entry_price <= 0:
        return {"first_event": NOT_EVALUATED, "detail": "missing_probe_or_price", "outcome": None}
    outcome = evaluate_candidate_outcome(
        as_of_ms=int(probe["as_of_ms"]),
        side=str(probe["side"]),
        action="PROBE",
        entry_price=float(entry_price),
        invalidation=probe.get("invalidation_level"),
        btc_rows=btc_rows,
        horizon_ms=int(horizon_ms),
        first_segment_ms=int(first_segment_ms),
        fee_pct=float(fee_pct),
        valid_space_pct=float(valid_space_pct),
    )
    label = classify_first_event(
        mfe_pct=outcome.mfe_pct,
        invalidation_ms=outcome.invalidation_ms,
        invalidation_before_mfe=outcome.invalidation_before_mfe,
        valid_space_pct=valid_space_pct,
    )
    if outcome.status != "EVALUATED":
        label = NOT_EVALUATED
    return {
        "first_event": label,
        "detail": outcome.detail,
        "outcome": outcome.to_dict(),
    }
