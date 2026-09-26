"""P3.9 数据合格池广度 — not a full-market breadth claim."""
from __future__ import annotations

from statistics import median
from typing import Any

from engine.coin_registry import DEFAULT_SYMBOLS_ORDER
from engine.three_early_shadow.p38a_eligibility import CORE_CONFIRMATION_SYMBOLS, TARGET_BTC_SYMBOL
from engine.three_early_shadow.p38d_eligibility import classify_symbol_layers

POOL_NAME = "数据合格池广度"
POOL_NAME_EN = "data_eligible_pool_breadth"


def pool_from_layers(layers: dict[str, dict[str, Any]]) -> dict[str, Any]:
    members = [
        s for s, row in layers.items()
        if s != TARGET_BTC_SYMBOL and row.get("data", {}).get("available")
    ]
    core_in = [s for s in CORE_CONFIRMATION_SYMBOLS if s in members]
    notionals = []
    exec_pass = 0
    for s in members:
        med = (layers[s].get("execution") or {}).get("notional_usdt_15m_median")
        if med is not None:
            notionals.append(float(med))
            if (layers[s].get("execution") or {}).get("notional_gate_pass"):
                exec_pass += 1
    old_exec_members = [
        s for s in members
        if (layers[s].get("execution") or {}).get("notional_gate_pass")
        and s not in CORE_CONFIRMATION_SYMBOLS
    ]
    notionals_sorted = sorted(notionals)

    def _pct(p: float) -> float | None:
        if not notionals_sorted:
            return None
        i = min(len(notionals_sorted) - 1, max(0, int(round((len(notionals_sorted) - 1) * p))))
        return notionals_sorted[i]

    return {
        "pool_name": POOL_NAME,
        "pool_name_en": POOL_NAME_EN,
        "members": sorted(members),
        "member_n": len(members),
        "core_in_pool": core_in,
        "core_share": round(len(core_in) / len(members), 4) if members else None,
        "notional_usdt_15m": {
            "n": len(notionals),
            "median": float(median(notionals)) if notionals else None,
            "p10": _pct(0.10),
            "p25": _pct(0.25),
            "p75": _pct(0.75),
            "p90": _pct(0.90),
            "execution_gate_pass_n": exec_pass,
            "execution_gate_pass_share": round(exec_pass / len(members), 4) if members else None,
        },
        "old_notional_gated_non_core_n": len(old_exec_members),
        "added_vs_old_notional_non_core": sorted(set(members) - set(old_exec_members) - set(CORE_CONFIRMATION_SYMBOLS)),
        "core_added_vs_old_mutex": sorted(core_in),
    }


def classify_macro_pool(
    as_of_ms: int,
    metas: dict,
    registry: dict,
    *,
    min_history_days: int,
    liquidity_window_days: int,
    min_median_notional: float,
) -> dict[str, Any]:
    layers = {
        sym: classify_symbol_layers(
            sym, as_of_ms, metas.get(sym), registry,
            min_history_days=min_history_days,
            liquidity_window_days=liquidity_window_days,
            min_median_notional=min_median_notional,
        )
        for sym in DEFAULT_SYMBOLS_ORDER
    }
    return {"layers": layers, "pool": pool_from_layers(layers)}


def summarize_pools(per_macro: list[dict[str, Any]]) -> dict[str, Any]:
    ns = [p["member_n"] for p in per_macro]
    shares = [p["core_share"] for p in per_macro if p.get("core_share") is not None]
    exec_shares = [
        (p.get("notional_usdt_15m") or {}).get("execution_gate_pass_share")
        for p in per_macro
    ]
    exec_shares = [x for x in exec_shares if x is not None]
    added = {}
    for p in per_macro:
        for s in p.get("added_vs_old_notional_non_core") or []:
            added[s] = added.get(s, 0) + 1
    return {
        "pool_name": POOL_NAME,
        "n_macros": len(per_macro),
        "member_n_min": min(ns) if ns else None,
        "member_n_median": float(median(ns)) if ns else None,
        "member_n_max": max(ns) if ns else None,
        "core_share_median": float(median(shares)) if shares else None,
        "execution_notional_pass_share_median": float(median(exec_shares)) if exec_shares else None,
        "symbols_most_often_added_vs_old_notional_gate": sorted(
            added.items(), key=lambda kv: (-kv[1], kv[0])
        )[:12],
        "do_not_call_this_full_market_breadth": True,
    }
