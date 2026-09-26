"""P3.4 extension labels: TRUE_BLOCK / FALSE_BLOCK / MISSED_BLOCK / CORRECT_ALLOW."""
from __future__ import annotations

from typing import Any

from engine.three_early_shadow.p34_outcomes import btc_path


def label_allow_or_block(
    *,
    blocked: bool,
    side: str,
    as_of_ms: int,
    entry_price: float,
    invalidation: float | None,
    btc_rows,
    obs: dict[str, Any],
) -> dict[str, Any]:
    if side not in {"UP", "DOWN"} or entry_price <= 0:
        return {"label": "NOT_EVALUATED", "reason": "non-directional"}
    horizon = int(obs["block_horizon_ms"])
    rapid = int(obs["rapid_adverse_ms"])
    adv_th = float(obs["significant_adverse_pct"])
    space_th = float(obs["valid_space_pct"])
    window = btc_path(btc_rows, as_of_ms, as_of_ms + horizon)
    if not window:
        return {"label": "NOT_EVALUATED", "reason": "no forward path"}
    if side == "DOWN":
        mae = max((p.high - entry_price) / entry_price for p in window)
        mfe = max((entry_price - p.low) / entry_price for p in window)
        rapid_pts = [p for p in window if p.arrival_ms <= as_of_ms + rapid]
        rapid_adv = max((p.high - entry_price) / entry_price for p in rapid_pts) if rapid_pts else 0.0
        structure_fail = any(p.close > invalidation for p in window) if invalidation else False
    else:
        mae = max((entry_price - p.low) / entry_price for p in window)
        mfe = max((p.high - entry_price) / entry_price for p in window)
        rapid_pts = [p for p in window if p.arrival_ms <= as_of_ms + rapid]
        rapid_adv = max((entry_price - p.low) / entry_price for p in rapid_pts) if rapid_pts else 0.0
        structure_fail = any(p.close < invalidation for p in window) if invalidation else False

    if blocked:
        if mae >= adv_th or structure_fail:
            return {
                "label": "TRUE_BLOCK",
                "mae": mae, "mfe": mfe, "structure_fail": structure_fail,
                "reason": "adverse or structure fail after a hypothetical chase",
            }
        if mfe >= space_th and mae < adv_th:
            return {
                "label": "FALSE_BLOCK",
                "mae": mae, "mfe": mfe, "structure_fail": structure_fail,
                "reason": "same-direction expansion without significant adverse",
            }
        return {"label": "NOT_EVALUATED", "mae": mae, "mfe": mfe, "reason": "blocked path mixed / small"}
    if rapid_adv >= adv_th:
        return {
            "label": "MISSED_BLOCK",
            "mae": mae, "mfe": mfe, "rapid_adverse": rapid_adv,
            "reason": "allowed then rapid adverse",
        }
    if mfe >= space_th:
        return {
            "label": "CORRECT_ALLOW",
            "mae": mae, "mfe": mfe,
            "reason": "allowed and captured same-direction space",
        }
    return {"label": "NOT_EVALUATED", "mae": mae, "mfe": mfe, "reason": "allowed path mixed / small"}
