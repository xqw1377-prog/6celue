"""SPES v2 Entry Policy — Field-driven entry decisions using R/V/A.

Replaces discrete regime classification (TREND/CHOP/HYBRID) with
continuous regime field dynamics.

R(t) ∈ [-1, +1]  — regime level (market structure position)
V(t) = R(t) - R(t-1)  — velocity (trend strengthening/weakening)
A(t) = V(t) - V(t-1)  — acceleration (expansion/collapse)

Entry decisions:
    MOMENTUM  — V > 0 and A > 0: trend breakout, follow direction
    DRIFT     — |V| < ε: stable drift, trail only
    REVERSION — R ≈ 0 and V stable: allow mean reversion
    BLOCK     — V > threshold and A > 0: block countertrend
"""
from __future__ import annotations

import math
import os
from dataclasses import dataclass


def _safe(v: float, default: float = 0.0) -> float:
    if v is None or (isinstance(v, float) and (math.isnan(v) or math.isinf(v))):
        return default
    return float(v)


@dataclass
class FieldPolicyResult:
    action: str          # ALLOW / BLOCK / REDUCE / TRAIL_ONLY
    regime_state: str    # MOMENTUM / DRIFT / REVERSION / EXPANSION / COLLAPSE
    position_mult: float # 0.0-1.0 position size multiplier
    omega_adjust: float  # omega threshold adjustment
    reason: str


DRIFT_ENTRY_THRESHOLD_REDUCTION: float = 0.70


def get_drift_entry_multiplier() -> float:
    return float(os.environ.get("V5_DRIFT_ENTRY_MULT", str(DRIFT_ENTRY_THRESHOLD_REDUCTION)) or str(DRIFT_ENTRY_THRESHOLD_REDUCTION))


def evaluate_field_policy(
    *,
    side: str,                # LONG / SHORT
    regime_score: float,      # R(t)
    regime_velocity: float,   # V(t)
    regime_acceleration: float, # A(t)
    omega: float,
    omega_low: float,
    trend_alignment: str,     # trend_follow / countertrend / neutral
    v_threshold: float = 0.05,
    a_threshold: float = 0.02,
    r_neutral_band: float = 0.15,
) -> FieldPolicyResult:
    """Evaluate entry policy using regime field dynamics.

    No discrete classification. Pure continuous decision.
    """
    side = str(side or "").upper()
    alignment = str(trend_alignment or "").upper()
    R = _safe(regime_score)
    V = _safe(regime_velocity)
    A = _safe(regime_acceleration)
    om = _safe(omega)
    om_low = _safe(omega_low)

    # ── Regime State Detection ─────────────────────────────────────
    if abs(V) > v_threshold and abs(A) > a_threshold:
        if V > 0 and A > 0:
            state = "EXPANSION"   # 趋势爆发
        elif V < 0 and A < 0:
            state = "COLLAPSE"    # regime 崩溃
        elif V > 0:
            state = "MOMENTUM"    # 趋势加速
        else:
            state = "DECELERATION" # 趋势减速
    elif abs(V) < v_threshold * 0.5:
        state = "DRIFT"           # 稳定漂移
    elif abs(R) < r_neutral_band:
        state = "REVERSION"       # 中性区震荡
    else:
        state = "MOMENTUM"        # 默认趋势

    # ── Entry Decision ─────────────────────────────────────────────
    is_bull = R > 0
    is_bear = R < 0
    is_countertrend = alignment == "COUNTERTREND"

    # Hard block: strong velocity + acceleration in opposite direction
    if is_countertrend and abs(V) > v_threshold and V * (1 if side == "LONG" else -1) < 0:
        return FieldPolicyResult(
            action="BLOCK",
            regime_state=state,
            position_mult=0.0,
            omega_adjust=0.0,
            reason=f"Field_Block_{side}_V={V:.3f}_A={A:.3f}_R={R:.3f}",
        )

    # Expansion + countertrend = block
    if state == "EXPANSION" and is_countertrend:
        return FieldPolicyResult(
            action="BLOCK",
            regime_state=state,
            position_mult=0.0,
            omega_adjust=0.0,
            reason=f"Field_Block_{side}_EXPANSION_R={R:.3f}",
        )

    # Collapse + trend_follow = reduce (trend may be ending)
    if state == "COLLAPSE" and not is_countertrend:
        return FieldPolicyResult(
            action="REDUCE",
            regime_state=state,
            position_mult=0.5,
            omega_adjust=0.3,
            reason=f"Field_Reduce_{side}_COLLAPSE_R={R:.3f}",
        )

    # DRIFT: allow but trail only
    if state == "DRIFT":
        if is_countertrend:
            # Neutral drift + countertrend = allow reversion
            return FieldPolicyResult(
                action="ALLOW",
                regime_state=state,
                position_mult=0.8,
                omega_adjust=0.0,
                reason=f"Field_Allow_{side}_DRIFT_REVERSION_R={R:.3f}",
            )
        else:
            return FieldPolicyResult(
                action="TRAIL_ONLY",
                regime_state=state,
                position_mult=1.0,
                omega_adjust=0.0,
                reason=f"Field_Trail_{side}_DRIFT_R={R:.3f}",
            )

    # MOMENTUM: allow trend follow, reduce countertrend
    if state == "MOMENTUM":
        if is_countertrend:
            # Moderate velocity countertrend = reduce
            if abs(V) > v_threshold * 0.5:
                return FieldPolicyResult(
                    action="REDUCE",
                    regime_state=state,
                    position_mult=0.6,
                    omega_adjust=0.2,
                    reason=f"Field_Reduce_{side}_MOMENTUM_CT_R={R:.3f}",
                )
            return FieldPolicyResult(
                action="ALLOW",
                regime_state=state,
                position_mult=0.8,
                omega_adjust=0.1,
                reason=f"Field_Allow_{side}_MOMENTUM_CT_R={R:.3f}",
            )
        else:
            # Trend follow in momentum = full size
            return FieldPolicyResult(
                action="ALLOW",
                regime_state=state,
                position_mult=1.0,
                omega_adjust=0.0,
                reason=f"Field_Allow_{side}_MOMENTUM_TF_R={R:.3f}",
            )

    # REVERSION: allow mean reversion
    if state == "REVERSION":
        return FieldPolicyResult(
            action="ALLOW",
            regime_state=state,
            position_mult=1.0,
            omega_adjust=0.0,
            reason=f"Field_Allow_{side}_REVERSION_R={R:.3f}",
        )

    # Default: allow
    return FieldPolicyResult(
        action="ALLOW",
        regime_state=state,
        position_mult=1.0,
        omega_adjust=0.0,
        reason=f"Field_Allow_{side}_{state}_R={R:.3f}",
    )
