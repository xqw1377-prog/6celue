"""MP1 outcomes. Future bars after t0 only. Isolated from the evidence builder."""
from __future__ import annotations

from typing import Any

from engine.mr_premise_shadow.mp0_truth import (
    freeze_edge_levels,
    label_premise_path,
    native_strategy_outcome,
)
from engine.mr_premise_shadow.mp1_series import load_mp1_prereg, slice_after


def build_outcome(
    *,
    episode_id: str,
    side: str,
    t0: int,
    bars: list[dict[str, Any]],
    entry_price: float,
    h_max_4h: float | None,
    l_min_4h: float | None,
    atr: float | None,
    primary_signal: dict[str, Any] | None = None,
    mp0_prereg: dict[str, Any] | None = None,
    mp1_prereg: dict[str, Any] | None = None,
) -> dict[str, Any]:
    cfg1 = mp1_prereg or load_mp1_prereg()
    t_eval = int(t0) + int(cfg1["horizon_ms"])
    future = slice_after(bars, t0, t_eval)
    edge = freeze_edge_levels(
        side=side,
        as_of_ms=int(t0),
        entry_price=float(entry_price),
        h_max_4h=h_max_4h,
        l_min_4h=l_min_4h,
        atr=atr,
        prereg=mp0_prereg,
    )
    path = label_premise_path(future, edge, prereg=mp0_prereg)
    native = native_strategy_outcome(primary_signal or {})
    mfe = None
    mae = None
    if future:
        highs = [float(b.get("high") or 0) for b in future]
        lows = [float(b.get("low") or 0) for b in future]
        ep = float(entry_price)
        if str(side).upper() == "LONG":
            mfe = max(highs) - ep if highs else None
            mae = ep - min(lows) if lows else None
        else:
            mfe = ep - min(lows) if lows else None
            mae = max(highs) - ep if highs else None
    return {
        "episode_id": episode_id,
        "t0": int(t0),
        "evaluation_end_at": t_eval,
        "premise_path_outcome": path["premise_path_outcome"],
        "native_strategy_outcome": native,
        "first_midline_hit_at": path.get("t_reversion_target"),
        "first_invalidation_hit_at": path.get("t_invalidation"),
        "mfe": mfe,
        "mae": mae,
        "window_complete": path.get("window_complete"),
        "expansion_without_target": path.get("expansion_without_target"),
        "frozen_edge": edge.to_dict(),
        "uses_bars_at_or_before_t0_for_path": False,
        "grants_entry_permission": False,
        "execution_order_id": "",
    }


build_mp0_outcome = build_outcome
