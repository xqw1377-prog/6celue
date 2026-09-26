"""Field Exit Policy — Exit decisions driven by R/V/A dynamics.

Replaces DESE + ATR + Trail + MaxRR with field-driven exit logic.
DESE/ATR/Trail degrade to safety bounds only.
"""
from __future__ import annotations

import math
from dataclasses import dataclass


def _safe(v: float, default: float = 0.0) -> float:
    if v is None or (isinstance(v, float) and (math.isnan(v) or math.isinf(v))):
        return default
    return float(v)


@dataclass
class FieldExitResult:
    action: str          # HOLD / TRAIL_ONLY / REDUCE / EXIT_IMMEDIATE
    reason: str
    trail_mode: str      # OFF / LIGHT / AGGRESSIVE
    size_mult: float     # 0.0-1.0


def evaluate_field_exit(
    *,
    r: float,
    v: float,
    a: float,
    pnl_r: float,         # current PnL in R multiples
    side: str = "LONG",
    collapse_threshold: float = -0.15,
    drift_threshold: float = 0.02,
    reversal_threshold: float = 0.0,
) -> FieldExitResult:
    """Evaluate exit policy using field dynamics.

    No discrete state machine. Pure continuous decision.
    """
    r = _safe(r)
    v = _safe(v)
    a = _safe(a)
    pnl = _safe(pnl_r)
    side = str(side or "").upper()

    # ── Regime Collapse: immediate exit ────────────────────────────
    if a < collapse_threshold:
        return FieldExitResult(
            action="EXIT_IMMEDIATE",
            reason=f"Field_Exit_COLLAPSE_a={a:.3f}",
            trail_mode="OFF",
            size_mult=0.0,
        )

    # ── Drift Decay: trail only when profitable ───────────────────
    if abs(v) < drift_threshold and pnl > 0.5:
        return FieldExitResult(
            action="TRAIL_ONLY",
            reason=f"Field_Trail_DRIFT_v={v:.3f}_pnl={pnl:.2f}R",
            trail_mode="AGGRESSIVE",
            size_mult=1.0,
        )

    # ── Reversal Risk: reduce when R and V conflict ───────────────
    # R positive but V negative (bullish structure weakening)
    if side == "LONG" and r > 0 and v < reversal_threshold:
        return FieldExitResult(
            action="REDUCE",
            reason=f"Field_Reduce_REVERSAL_R={r:.3f}_V={v:.3f}",
            trail_mode="LIGHT",
            size_mult=0.6,
        )
    # R negative but V positive (bearish structure weakening)
    if side == "SHORT" and r < 0 and v > reversal_threshold:
        return FieldExitResult(
            action="REDUCE",
            reason=f"Field_Reduce_REVERSAL_R={r:.3f}_V={v:.3f}",
            trail_mode="LIGHT",
            size_mult=0.6,
        )

    # ── Momentum Expansion: hold with aggressive trail ─────────────
    if abs(v) > 0.05 and abs(a) > 0.02:
        # Strong momentum aligned with side
        if (side == "LONG" and v > 0) or (side == "SHORT" and v < 0):
            return FieldExitResult(
                action="HOLD",
                reason=f"Field_Hold_EXPANSION_V={v:.3f}_A={a:.3f}",
                trail_mode="AGGRESSIVE",
                size_mult=1.0,
            )

    # ── Default: hold with standard trail ──────────────────────────
    return FieldExitResult(
        action="HOLD",
        reason=f"Field_Hold_R={r:.3f}_V={v:.3f}",
        trail_mode="LIGHT",
        size_mult=1.0,
    )
