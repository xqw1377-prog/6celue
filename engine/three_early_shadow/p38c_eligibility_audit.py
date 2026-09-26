"""P3.8C eligibility-gate audit — no model changes, no backfill, no gate lowering."""
from __future__ import annotations

from collections import Counter, defaultdict
from typing import Any

from engine.coin_registry import DEFAULT_SYMBOLS_ORDER
from engine.three_early_shadow.p38a_eligibility import (
    CORE_CONFIRMATION_SYMBOLS,
    MIN_BREADTH_ALTS,
    TARGET_BTC_SYMBOL,
    classify_symbol_eligibility,
)

HISTORY_MISSING = frozenset({"SOURCE_HISTORY_MISSING", "SOURCE_GAP"})
DATA_COMPLETE_UNQUALIFIED = frozenset({"NOT_LISTED_AS_OF", "LISTED_HISTORY_INSUFFICIENT"})

LIQUIDITY_UNIT = {
    "notional_formula": "close * volume on completed 15m bars",
    "volume_unit": "Binance USDM base-asset quantity (contracts)",
    "notional_unit": "USDT (approx quote notional per 15m bar)",
    "aggregation": "median of those 15m notionals",
    "window": "rolling 30 calendar days ending at as_of",
    "as_of_filter": "start_ms in [as_of-30d, as_of) and end_ms <= as_of",
    "bar_completeness": "15m bar kept only if five 3m bars fill the interval",
    "threshold": 5_000_000.0,
    "not_daily_volume": True,
    "not_coin_count": True,
}


def split_fail_gate(row: dict[str, Any]) -> str:
    status = str(row.get("status") or "")
    detail = row.get("detail")
    if status == "ELIGIBLE":
        return "ELIGIBLE"
    if status == "SOURCE_HISTORY_MISSING":
        return "SOURCE_HISTORY_MISSING"
    if status == "SOURCE_GAP":
        return "SOURCE_GAP"
    if status == "NOT_LISTED_AS_OF":
        return "NOT_LISTED_AS_OF"
    if status == "LISTED_HISTORY_INSUFFICIENT":
        text = detail if isinstance(detail, str) else str(detail or "")
        if "liquidity below threshold" in text:
            return "LIQUIDITY_BELOW_THRESHOLD"
        return "LISTED_AGE_INSUFFICIENT"
    return status or "UNKNOWN"


def classify_transition_cause(before: dict, after: dict) -> str:
    b_ok = bool(before.get("eligible_for_full_candidate_evaluation"))
    a_ok = bool(after.get("eligible_for_full_candidate_evaluation"))
    if b_ok == a_ok:
        return "UNCHANGED"
    if (not b_ok) and a_ok:
        return "DATA_REPAIR_UNLOCK"
    b_alts = set((before.get("gaps") or {}).get("dynamic_breadth", {}).get("eligible_alts_sample") or [])
    a_alts = set((after.get("gaps") or {}).get("dynamic_breadth", {}).get("eligible_alts_sample") or [])
    core_in_before = bool(b_alts & set(CORE_CONFIRMATION_SYMBOLS))
    a_block = after.get("blocking_dimensions") or []
    bnb = None
    for row in (after.get("gaps") or {}).get("core_confirmation_pool") or []:
        if row.get("symbol") == "BNBUSDT":
            bnb = row
            break
    if "dynamic_breadth" in a_block and core_in_before and "SOLUSDT" not in a_alts and "ETHUSDT" not in a_alts:
        return "CONTRACT_CORE_EXCLUDED_FROM_BREADTH"
    if "core_confirmation_pool" in a_block and bnb and split_fail_gate(bnb) == "LIQUIDITY_BELOW_THRESHOLD":
        return "BNB_LIQUIDITY_GATE"
    if b_ok and not a_ok:
        return "ELIGIBILITY_RECLASSIFICATION"
    return "OTHER"


def _pool_counterfactual_alts(classifications: dict[str, dict]) -> list[str]:
    """Core coins may count as breadth members; BTC never does. Not used for official coverage."""
    return sorted(
        sym for sym, row in classifications.items()
        if sym != TARGET_BTC_SYMBOL and row.get("status") == "ELIGIBLE"
    )


def audit_one_macro(
    before: dict[str, Any],
    after: dict[str, Any],
    classifications: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    core_rows = [classifications[s] for s in CORE_CONFIRMATION_SYMBOLS if s in classifications]
    core_fail = [r for r in core_rows if r.get("status") != "ELIGIBLE"]
    alts_current = [
        s for s, r in classifications.items()
        if s not in {TARGET_BTC_SYMBOL, *CORE_CONFIRMATION_SYMBOLS} and r.get("status") == "ELIGIBLE"
    ]
    alts_if_core_allowed = _pool_counterfactual_alts(classifications)
    drop_reasons = []
    for s, r in sorted(classifications.items()):
        if s == TARGET_BTC_SYMBOL:
            continue
        gate = split_fail_gate(r)
        if gate != "ELIGIBLE":
            drop_reasons.append({
                "symbol": s,
                "fail_gate": gate,
                "status": r.get("status"),
                "repairable": bool(r.get("repairable")),
                "detail": r.get("detail") if isinstance(r.get("detail"), str) else r.get("detail"),
                "bucket": "HISTORY_MISSING" if gate in HISTORY_MISSING else "DATA_COMPLETE_UNQUALIFIED",
            })
    return {
        "macro_regime_id": after.get("macro_regime_id") or before.get("macro_regime_id"),
        "side": after.get("side") or before.get("side"),
        "as_of_utc": after.get("as_of_utc") or before.get("as_of_utc"),
        "before_full_eligible": bool(before.get("eligible_for_full_candidate_evaluation")),
        "after_full_eligible": bool(after.get("eligible_for_full_candidate_evaluation")),
        "transition": classify_transition_cause(before, after),
        "before_pools": before.get("pool_completeness") or {},
        "after_pools": after.get("pool_completeness") or {},
        "before_blocking": before.get("blocking_dimensions") or [],
        "after_blocking": after.get("blocking_dimensions") or [],
        "core_contract": "ALL of ETH, SOL, BNB must be ELIGIBLE; one fail fails the whole pool",
        "core_fail_symbols": [
            {"symbol": r["symbol"], "fail_gate": split_fail_gate(r), "detail": r.get("detail")}
            for r in core_fail
        ],
        "candidate_universe_n": len(DEFAULT_SYMBOLS_ORDER),
        "eligible_alts_current_rule": len(alts_current),
        "eligible_alts_if_core_allowed": len(alts_if_core_allowed),
        "breadth_threshold": MIN_BREADTH_ALTS,
        "breadth_current_pass": len(alts_current) >= MIN_BREADTH_ALTS,
        "breadth_if_core_allowed_pass": len(alts_if_core_allowed) >= MIN_BREADTH_ALTS,
        "alts_current_sample": sorted(alts_current)[:16],
        "alts_if_core_allowed_sample": alts_if_core_allowed[:16],
        "symbol_drop_reasons": drop_reasons,
    }


def build_macro_diff_table(
    before_rows: list[dict[str, Any]],
    after_rows: list[dict[str, Any]],
    per_macro_classifications: dict[str, dict[str, dict[str, Any]]],
) -> list[dict[str, Any]]:
    after_by = {r["macro_regime_id"]: r for r in after_rows}
    out = []
    for before in before_rows:
        mid = before["macro_regime_id"]
        after = after_by[mid]
        out.append(audit_one_macro(before, after, per_macro_classifications[mid]))
    return out


def build_symbol_fail_table(
    per_macro_classifications: dict[str, dict[str, dict[str, Any]]],
) -> list[dict[str, Any]]:
    n_macro = len(per_macro_classifications)
    by_sym: dict[str, dict[str, Any]] = {}
    for sym in DEFAULT_SYMBOLS_ORDER:
        by_sym[sym] = {
            "symbol": sym,
            "role": (
                "target_btc" if sym == TARGET_BTC_SYMBOL
                else "core_confirmation" if sym in CORE_CONFIRMATION_SYMBOLS
                else "dynamic_breadth_candidate"
            ),
            "n_macros": n_macro,
            "n_eligible": 0,
            "n_history_missing": 0,
            "n_data_complete_unqualified": 0,
            "fail_gate_counts": Counter(),
            "median_notional_samples": [],
        }
    for classed in per_macro_classifications.values():
        for sym, row in classed.items():
            rec = by_sym.get(sym)
            if rec is None:
                continue
            gate = split_fail_gate(row)
            rec["fail_gate_counts"][gate] += 1
            if gate == "ELIGIBLE":
                rec["n_eligible"] += 1
            elif gate in HISTORY_MISSING:
                rec["n_history_missing"] += 1
            else:
                rec["n_data_complete_unqualified"] += 1
            detail = row.get("detail")
            if isinstance(detail, str) and "median=" in detail:
                try:
                    rec["median_notional_samples"].append(float(detail.split("median=")[1].split()[0]))
                except Exception:
                    pass
    rows = []
    for rec in by_sym.values():
        counts = dict(rec["fail_gate_counts"])
        samples = rec.pop("median_notional_samples")
        rec["fail_gate_counts"] = dict(counts)
        rec["liquidity_fail_median_usdt_15m"] = (
            round(sorted(samples)[len(samples) // 2], 0) if samples else None
        )
        rec["still_needs_backfill"] = rec["n_history_missing"] > 0
        rec["contract_gate_not_data"] = rec["n_data_complete_unqualified"] > 0 and rec["n_history_missing"] == 0
        rows.append(rec)
    return rows


def summarize_audit(macro_table: list[dict[str, Any]], symbol_table: list[dict[str, Any]]) -> dict[str, Any]:
    trans = Counter(r["transition"] for r in macro_table)
    pass_to_fail = [r for r in macro_table if r["before_full_eligible"] and not r["after_full_eligible"]]
    fail_to_pass = [r for r in macro_table if (not r["before_full_eligible"]) and r["after_full_eligible"]]
    official_up = sum(1 for r in macro_table if r["side"] == "UP" and r["after_full_eligible"])
    official_down = sum(1 for r in macro_table if r["side"] == "DOWN" and r["after_full_eligible"])
    cf_breadth_pass = sum(1 for r in macro_table if r["breadth_if_core_allowed_pass"])
    return {
        "liquidity_unit": LIQUIDITY_UNIT,
        "core_contract": "core_confirmation_pool_complete = ALL(ETH, SOL, BNB) ELIGIBLE",
        "core_is_not_a_count_threshold": True,
        "core_dynamic_mutex_current": True,
        "core_dynamic_mutex_user_correction": "pools need not be exclusive; prevent double-weighting in scores",
        "transition_counts": dict(trans),
        "pass_to_fail_ids": [r["macro_regime_id"] for r in pass_to_fail],
        "fail_to_pass_ids": [r["macro_regime_id"] for r in fail_to_pass],
        "official_full_eligible": {"UP": official_up, "DOWN": official_down},
        "counterfactual_breadth_pass_macros": cf_breadth_pass,
        "symbols_history_missing_any": [s["symbol"] for s in symbol_table if s["n_history_missing"]],
        "symbols_unqualified_only": [s["symbol"] for s in symbol_table if s["contract_gate_not_data"]],
        "recommendation": _recommendation(symbol_table, pass_to_fail, trans),
    }


def _recommendation(symbol_table, pass_to_fail, trans: Counter) -> str:
    history = [s for s in symbol_table if s["n_history_missing"]]
    if trans.get("CONTRACT_CORE_EXCLUDED_FROM_BREADTH") or any(
        r["transition"] == "CONTRACT_CORE_EXCLUDED_FROM_BREADTH" for r in pass_to_fail
    ):
        if not history:
            return "REVISE_ELIGIBILITY_CONTRACT"
        return "REVISE_ELIGIBILITY_CONTRACT_THEN_SELECTIVE_BACKFILL"
    if history:
        return "STILL_NEED_DATA"
    return "REVISE_ELIGIBILITY_CONTRACT"
