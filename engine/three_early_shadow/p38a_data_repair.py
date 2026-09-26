"""P3.8A data repair assessment — priority symbols and backfill recommendations."""
from __future__ import annotations

from typing import Any

from engine.three_early_shadow.p38a_eligibility import (
    CORE_CONFIRMATION_SYMBOLS,
    TARGET_BTC_SYMBOL,
    classify_symbol_eligibility,
    load_instrument_registry,
)
from engine.three_early_shadow.p36b_universe import load_symbol_metas

PRIORITY_SYMBOLS = (TARGET_BTC_SYMBOL,) + CORE_CONFIRMATION_SYMBOLS


def assess_data_repair_needs(
    as_of_samples_ms: list[int],
    *,
    min_history_days: int = 90,
    liquidity_window_days: int = 30,
    min_median_notional: float = 5_000_000.0,
) -> dict[str, Any]:
    registry = load_instrument_registry()
    metas = load_symbol_metas()
    rows = []
    for sym in PRIORITY_SYMBOLS:
        meta = metas.get(sym)
        statuses = [
            classify_symbol_eligibility(
                sym, as_of, meta, registry,
                min_history_days=min_history_days,
                liquidity_window_days=liquidity_window_days,
                min_median_notional=min_median_notional,
            )
            for as_of in as_of_samples_ms
        ]
        repairable_hits = [s for s in statuses if s["status"] in {"SOURCE_HISTORY_MISSING", "SOURCE_GAP"}]
        rows.append({
            "symbol": sym,
            "priority": "target_btc" if sym == TARGET_BTC_SYMBOL else "core_confirmation",
            "sample_statuses": statuses,
            "repairable_at_samples": len(repairable_hits),
            "recommended_action": (
                "backfill_local_parquet_before_as_of"
                if repairable_hits
                else "no_repair_needed_at_samples"
            ),
        })
    return {
        "priority_symbols": list(PRIORITY_SYMBOLS),
        "dynamic_breadth_note": "breadth_threshold remains 4 alts; do not lower gate",
        "symbol_assessments": rows,
        "sync_script": "scripts/sync_backtest_data_daily.py",
    }
