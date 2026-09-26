"""P3.8D three-layer eligibility — DATA / EVIDENCE / EXECUTION."""
from __future__ import annotations

from typing import Any

from engine.coin_registry import DEFAULT_SYMBOLS_ORDER
from engine.three_early_shadow.p38a_eligibility import (
    CORE_CONFIRMATION_SYMBOLS,
    TARGET_BTC_SYMBOL,
    classify_symbol_eligibility,
)

MIN_CORE_MEMBERS = 2
MIN_BREADTH_MEMBERS = 4
EXECUTION_NOT_EVALUATED = "EXECUTION_NOT_EVALUATED"
EVIDENCE_GAPS = ("structure", "propagation", "behavior", "freshness")


def classify_symbol_layers(
    symbol: str,
    as_of_ms: int,
    meta,
    registry: dict,
    *,
    min_history_days: int,
    liquidity_window_days: int,
    min_median_notional: float,
) -> dict[str, Any]:
    data = classify_symbol_eligibility(
        symbol, as_of_ms, meta, registry,
        min_history_days=min_history_days,
        liquidity_window_days=liquidity_window_days,
        min_median_notional=min_median_notional,
        apply_notional_gate=False,
    )
    data_ok = data.get("status") == "ELIGIBLE"
    med = data.get("median_notional_usdt_15m")
    exec_notional_ok = med is not None and float(med) >= float(min_median_notional)
    return {
        "symbol": symbol,
        "data": {
            "available": data_ok,
            "status": data.get("status") if not data_ok else "DATA_AVAILABLE",
            "detail": data.get("detail"),
            "repairable": data.get("repairable"),
        },
        "execution": {
            "notional_usdt_15m_median": med,
            "notional_gate_pass": exec_notional_ok,
            "notional_threshold": min_median_notional,
            "book": EXECUTION_NOT_EVALUATED,
            "slippage": EXECUTION_NOT_EVALUATED,
            "liquidation_safety": EXECUTION_NOT_EVALUATED,
            "execution_ready": False,
        },
    }


def evidence_from_layers(layers: dict[str, dict[str, Any]]) -> dict[str, Any]:
    core_ok_syms = [
        s for s in CORE_CONFIRMATION_SYMBOLS
        if (layers.get(s) or {}).get("data", {}).get("available")
    ]
    breadth_members = [
        s for s, row in layers.items()
        if s != TARGET_BTC_SYMBOL and row.get("data", {}).get("available")
    ]
    candidates = [s for s in DEFAULT_SYMBOLS_ORDER if s != TARGET_BTC_SYMBOL]
    missing = [s for s in candidates if not (layers.get(s) or {}).get("data", {}).get("available")]
    core_complete = len(core_ok_syms) >= MIN_CORE_MEMBERS
    breadth_complete = len(breadth_members) >= MIN_BREADTH_MEMBERS
    return {
        "core_available": core_ok_syms,
        "core_available_n": len(core_ok_syms),
        "min_core_members": MIN_CORE_MEMBERS,
        "core_confirmation_pool_complete": core_complete,
        "breadth_members": sorted(breadth_members),
        "breadth_member_n": len(breadth_members),
        "min_breadth_members": MIN_BREADTH_MEMBERS,
        "dynamic_breadth_pool_complete": breadth_complete,
        "candidate_n": len(candidates),
        "missing_n": len(missing),
        "missing_ratio": round(len(missing) / len(candidates), 4) if candidates else 1.0,
        "missing_symbols_sample": missing[:16],
        "target_btc_data_available": bool((layers.get(TARGET_BTC_SYMBOL) or {}).get("data", {}).get("available")),
    }


def apply_new_contract_to_frozen_row(
    frozen_row: dict[str, Any],
    layers: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    ev = evidence_from_layers(layers)
    blocking: list[str] = []
    if not ev["target_btc_data_available"]:
        blocking.append("target_btc_data")
    if not ev["core_confirmation_pool_complete"]:
        blocking.append("core_confirmation_pool")
    if not ev["dynamic_breadth_pool_complete"]:
        blocking.append("dynamic_breadth")
    gaps = frozen_row.get("gaps") or {}
    for dim in EVIDENCE_GAPS:
        gap = gaps.get(dim) or {}
        if gap.get("complete") is False:
            blocking.append(dim)
    evidence_complete = (
        ev["target_btc_data_available"]
        and ev["core_confirmation_pool_complete"]
        and ev["dynamic_breadth_pool_complete"]
        and all((gaps.get(dim) or {}).get("complete") is not False for dim in EVIDENCE_GAPS)
    )
    return {
        "macro_regime_id": frozen_row["macro_regime_id"],
        "side": frozen_row.get("side"),
        "as_of_ms": frozen_row.get("as_of_ms"),
        "as_of_utc": frozen_row.get("as_of_utc"),
        "old_full_eligible": bool(frozen_row.get("eligible_for_full_candidate_evaluation")),
        "old_blocking": frozen_row.get("blocking_dimensions") or [],
        "old_pools": frozen_row.get("pool_completeness") or {},
        "new_evidence": ev,
        "new_blocking": blocking,
        "new_full_eligible": evidence_complete,
        "execution_not_evaluated": EXECUTION_NOT_EVALUATED,
        "bnb_execution_notional_pass": bool(
            (layers.get("BNBUSDT") or {}).get("execution", {}).get("notional_gate_pass")
        ),
        "change_reason": _change_reason(frozen_row, ev, evidence_complete),
    }


def _change_reason(frozen_row: dict, ev: dict, new_ok: bool) -> str:
    old_ok = bool(frozen_row.get("eligible_for_full_candidate_evaluation"))
    if old_ok and new_ok:
        return "UNCHANGED_PASS"
    if (not old_ok) and (not new_ok):
        return "UNCHANGED_FAIL"
    if old_ok and not new_ok:
        return "REGRESSED"
    old_block = frozen_row.get("blocking_dimensions") or []
    if "dynamic_breadth" in old_block and ev["dynamic_breadth_pool_complete"]:
        return "R3_CORE_BREADTH_OVERLAP"
    if "core_confirmation_pool" in old_block and ev["core_confirmation_pool_complete"]:
        if ev["core_available_n"] < 3:
            return "R2_CORE_MIN_MEMBERS"
        return "R1_NOTIONAL_MOVED_TO_EXECUTION"
    return "CONTRACT_UNLOCK"


def side_by_side(rows: list[dict[str, Any]]) -> dict[str, Any]:
    def _count(key: str) -> dict[str, int]:
        return {
            "UP": sum(1 for r in rows if r.get("side") == "UP" and r.get(key)),
            "DOWN": sum(1 for r in rows if r.get("side") == "DOWN" and r.get(key)),
        }
    return {
        "old_full_eligible": _count("old_full_eligible"),
        "new_full_eligible": _count("new_full_eligible"),
        "gates": {"TREND_UP": 10, "TREND_DOWN": 10},
        "old_status": _gate(_count("old_full_eligible")),
        "new_status": _gate(_count("new_full_eligible")),
        "change_reason_counts": _reason_counts(rows),
    }


def _gate(counts: dict[str, int]) -> str:
    ok = counts["UP"] >= 10 and counts["DOWN"] >= 10
    return "PASS" if ok else "FULL_FEATURE_MACRO_COVERAGE_FAIL"


def _reason_counts(rows: list[dict[str, Any]]) -> dict[str, int]:
    out: dict[str, int] = {}
    for r in rows:
        k = str(r.get("change_reason") or "")
        out[k] = out.get(k, 0) + 1
    return out
