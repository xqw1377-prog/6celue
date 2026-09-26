"""P3.8A frozen confirmation lead timing convention."""
from __future__ import annotations

from typing import Any

MS_PER_MIN = 60 * 1000

# confirmation_lead_minutes = operational_breakout_time - confirmation_time
# > 0  confirmation before breakout (early)
# = 0  same bar
# < 0  confirmation after breakout (late)


def confirmation_lead_minutes(
    operational_breakout_ms: int | None,
    confirmation_ms: int | None,
) -> float | None:
    if operational_breakout_ms is None or confirmation_ms is None:
        return None
    return round((operational_breakout_ms - confirmation_ms) / MS_PER_MIN, 4)


def legacy_lead_minutes_wrong_sign(
    operational_breakout_ms: int | None,
    confirmation_ms: int | None,
) -> float | None:
    """P3.7/P3.8 used (confirmation - breakout); retained for audit only."""
    if operational_breakout_ms is None or confirmation_ms is None:
        return None
    return round((confirmation_ms - operational_breakout_ms) / MS_PER_MIN, 4)


def timing_bundle(
    operational_breakout_ms: int | None,
    confirmation_ms: int | None,
) -> dict[str, Any]:
    lead = confirmation_lead_minutes(operational_breakout_ms, confirmation_ms)
    legacy = legacy_lead_minutes_wrong_sign(operational_breakout_ms, confirmation_ms)
    sign_error = None
    if legacy is not None and legacy > 0:
        sign_error = "SIGN_CONVENTION_ERROR: legacy positive meant post-breakout late"
    elif legacy is not None and lead is not None and lead == -legacy and lead > 0:
        sign_error = "SIGN_CONVENTION_ERROR: legacy sign inverted vs P3.8A convention"
    interpretation = None
    if lead is not None:
        if lead > 0:
            interpretation = "EARLY_BEFORE_BREAKOUT"
        elif lead < 0:
            interpretation = "LATE_AFTER_BREAKOUT"
        else:
            interpretation = "AT_BREAKOUT"
    return {
        "confirmation_lead_minutes": lead,
        "legacy_early_confirmed_lead_minutes": legacy,
        "legacy_field_status": sign_error or "SUPERSEDED_BY_P38A",
        "timing_interpretation": interpretation,
    }


TIMING_METRIC_UNVERIFIED = "TIMING_METRIC_UNVERIFIED"
