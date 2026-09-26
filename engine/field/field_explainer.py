"""Field Explainer — Human-readable explanations of field decisions.

Generates diagnostic output for dashboard and logging.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass
class FieldExplanation:
    symbol: str
    r: float
    v: float
    a: float
    regime_state: str
    entry_action: str
    exit_action: str
    size_mult: float
    components: dict[str, float]
    reason: str


def classify_field_state(r: float, v: float, a: float) -> str:
    """Classify current field state into human-readable label."""
    if abs(v) > 0.05 and abs(a) > 0.02:
        if v > 0 and a > 0:
            return "EXPANSION"
        elif v < 0 and a < 0:
            return "COLLAPSE"
        elif v > 0:
            return "MOMENTUM"
        else:
            return "DECELERATION"
    elif abs(v) < 0.02:
        return "DRIFT"
    elif abs(r) < 0.15:
        return "REVERSION"
    else:
        return "MOMENTUM"


def explain_field(
    symbol: str,
    r: float,
    v: float,
    a: float,
    ema_score: float = 0.0,
    breadth_score: float = 0.0,
    momentum_score: float = 0.0,
    adx_score: float = 0.0,
    entry_action: str = "",
    exit_action: str = "",
    size_mult: float = 1.0,
    reason: str = "",
) -> FieldExplanation:
    """Generate human-readable explanation of field state."""
    state = classify_field_state(r, v, a)

    return FieldExplanation(
        symbol=symbol,
        r=round(r, 4),
        v=round(v, 4),
        a=round(a, 4),
        regime_state=state,
        entry_action=entry_action,
        exit_action=exit_action,
        size_mult=round(size_mult, 3),
        components={
            "ema": round(ema_score, 3),
            "breadth": round(breadth_score, 3),
            "momentum": round(momentum_score, 3),
            "adx": round(adx_score, 3),
        },
        reason=reason,
    )


def format_field_log(exp: FieldExplanation) -> str:
    """Format field explanation for logging."""
    return (
        f"[Field] {exp.symbol}: R={exp.r:+.4f} V={exp.v:+.4f} A={exp.a:+.4f} "
        f"state={exp.regime_state} entry={exp.entry_action} exit={exp.exit_action} "
        f"size={exp.size_mult:.2f} reason={exp.reason}"
    )
