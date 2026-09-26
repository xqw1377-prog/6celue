"""P3.8A as-of eligibility — instrument listing vs local history semantics."""
from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pandas as pd

from engine.three_early_shadow.p36b_universe import SymbolMeta

ROOT = Path(__file__).resolve().parents[2]
REGISTRY_PATH = ROOT / "tests" / "fixtures" / "three_early" / "p38a_instrument_listing_registry.json"

ELIGIBILITY_STATUSES = (
    "NOT_LISTED_AS_OF",
    "LISTED_HISTORY_INSUFFICIENT",
    "SOURCE_HISTORY_MISSING",
    "SOURCE_GAP",
    "ELIGIBLE",
)

MS_PER_DAY = 24 * 60 * 60 * 1000
BAR_15M_MS = 15 * 60 * 1000

CORE_CONFIRMATION_SYMBOLS = ("ETHUSDT", "SOLUSDT", "BNBUSDT")
TARGET_BTC_SYMBOL = "BTCUSDT"
MIN_BREADTH_ALTS = 4


@dataclass(frozen=True)
class InstrumentRecord:
    symbol: str
    instrument_listing_ms: int | None
    source: str


def load_instrument_registry(path: Path | None = None) -> dict[str, InstrumentRecord]:
    target = path or REGISTRY_PATH
    if not target.exists():
        return {}
    raw = json.loads(target.read_text(encoding="utf-8"))
    out: dict[str, InstrumentRecord] = {}
    for sym, row in (raw.get("instruments") or {}).items():
        out[sym] = InstrumentRecord(
            symbol=sym,
            instrument_listing_ms=int(row["instrument_listing_ms"]) if row.get("instrument_listing_ms") else None,
            source=str(row.get("source") or "registry"),
        )
    return out


def _median_notional(bars: tuple, as_of_ms: int, window_days: int) -> float | None:
    window_ms = window_days * MS_PER_DAY
    lo = as_of_ms - window_ms
    vals = [
        float(b["close"]) * float(b["volume"])
        for b in bars
        if lo <= b["start_ms"] < as_of_ms and b["end_ms"] <= as_of_ms
    ]
    if not vals:
        return None
    return float(pd.Series(vals).median())


def _continuity_detail(bars: tuple, as_of_ms: int, window_days: int) -> dict[str, Any]:
    window_ms = window_days * MS_PER_DAY
    lo = as_of_ms - window_ms
    seen = {int(b["start_ms"]) for b in bars if lo <= b["start_ms"] < as_of_ms}
    expected = int(window_ms // BAR_15M_MS)
    ratio = len(seen) / expected if expected else 1.0
    return {
        "expected_bars": expected,
        "seen_bars": len(seen),
        "continuity_ratio": round(ratio, 4),
        "pass": ratio >= 0.92,
    }


def classify_symbol_eligibility(
    symbol: str,
    as_of_ms: int,
    meta: SymbolMeta | None,
    registry: dict[str, InstrumentRecord],
    *,
    min_history_days: int,
    liquidity_window_days: int,
    min_median_notional: float,
    apply_notional_gate: bool = True,
) -> dict[str, Any]:
    local_first_ms = int(meta.listing_start_ms) if meta else None
    local_last_ms = int(meta.listing_end_ms) if meta else None
    inst = registry.get(symbol)
    instrument_listing_ms = inst.instrument_listing_ms if inst else None

    instrument_listing_age_days = None
    local_history_available_age_days = None
    if instrument_listing_ms is not None:
        instrument_listing_age_days = round((as_of_ms - instrument_listing_ms) / MS_PER_DAY, 2)
    if local_first_ms is not None:
        local_history_available_age_days = round((as_of_ms - local_first_ms) / MS_PER_DAY, 2)

    if meta is None:
        return {
            "symbol": symbol,
            "status": "SOURCE_HISTORY_MISSING",
            "instrument_listing_age_days": instrument_listing_age_days,
            "local_history_available_age_days": local_history_available_age_days,
            "detail": "no local parquet series",
            "repairable": True,
        }

    if instrument_listing_ms is not None and as_of_ms < instrument_listing_ms:
        return {
            "symbol": symbol,
            "status": "NOT_LISTED_AS_OF",
            "instrument_listing_age_days": instrument_listing_age_days,
            "local_history_available_age_days": local_history_available_age_days,
            "instrument_listing_ms": instrument_listing_ms,
            "detail": "exchange instrument not live at as_of",
            "repairable": False,
        }

    if instrument_listing_ms is not None:
        if (as_of_ms - instrument_listing_ms) < min_history_days * MS_PER_DAY:
            return {
                "symbol": symbol,
                "status": "LISTED_HISTORY_INSUFFICIENT",
                "instrument_listing_age_days": instrument_listing_age_days,
                "local_history_available_age_days": local_history_available_age_days,
                "detail": f"instrument listed but age < {min_history_days}d at as_of",
                "repairable": False,
            }

    needed_local_start = as_of_ms - min_history_days * MS_PER_DAY
    if local_first_ms > needed_local_start:
        return {
            "symbol": symbol,
            "status": "SOURCE_HISTORY_MISSING",
            "instrument_listing_age_days": instrument_listing_age_days,
            "local_history_available_age_days": local_history_available_age_days,
            "local_first_ms": local_first_ms,
            "needed_local_start_ms": needed_local_start,
            "detail": "instrument was listed; local series starts too late for contract window",
            "repairable": True,
        }

    if as_of_ms > local_last_ms:
        return {
            "symbol": symbol,
            "status": "SOURCE_HISTORY_MISSING",
            "instrument_listing_age_days": instrument_listing_age_days,
            "local_history_available_age_days": local_history_available_age_days,
            "detail": "as_of beyond local parquet end",
            "repairable": True,
        }

    med = _median_notional(meta.bars_15m, as_of_ms, liquidity_window_days)
    if med is None:
        return {
            "symbol": symbol,
            "status": "SOURCE_GAP",
            "instrument_listing_age_days": instrument_listing_age_days,
            "local_history_available_age_days": local_history_available_age_days,
            "detail": "liquidity lookback empty at as_of",
            "repairable": True,
            "median_notional_usdt_15m": None,
        }
    if apply_notional_gate and med < min_median_notional:
        return {
            "symbol": symbol,
            "status": "LISTED_HISTORY_INSUFFICIENT",
            "instrument_listing_age_days": instrument_listing_age_days,
            "local_history_available_age_days": local_history_available_age_days,
            "detail": f"liquidity below threshold median={med:.0f}",
            "repairable": False,
            "median_notional_usdt_15m": med,
        }

    cont = _continuity_detail(meta.bars_15m, as_of_ms, liquidity_window_days)
    if not cont["pass"]:
        return {
            "symbol": symbol,
            "status": "SOURCE_GAP",
            "instrument_listing_age_days": instrument_listing_age_days,
            "local_history_available_age_days": local_history_available_age_days,
            "detail": cont,
            "repairable": True,
        }

    return {
        "symbol": symbol,
        "status": "ELIGIBLE",
        "instrument_listing_age_days": instrument_listing_age_days,
        "local_history_available_age_days": local_history_available_age_days,
        "detail": None,
        "repairable": False,
        "median_notional_usdt_15m": med,
    }


def diagnose_pools(
    as_of_ms: int,
    metas: dict[str, SymbolMeta],
    registry: dict[str, InstrumentRecord],
    *,
    min_history_days: int,
    liquidity_window_days: int,
    min_median_notional: float,
) -> dict[str, Any]:
    btc = classify_symbol_eligibility(
        TARGET_BTC_SYMBOL, as_of_ms, metas.get(TARGET_BTC_SYMBOL), registry,
        min_history_days=min_history_days,
        liquidity_window_days=liquidity_window_days,
        min_median_notional=min_median_notional,
    )
    core_rows = [
        classify_symbol_eligibility(
            sym, as_of_ms, metas.get(sym), registry,
            min_history_days=min_history_days,
            liquidity_window_days=liquidity_window_days,
            min_median_notional=min_median_notional,
        )
        for sym in CORE_CONFIRMATION_SYMBOLS
    ]
    eligible_alts = []
    core_set = frozenset(CORE_CONFIRMATION_SYMBOLS)
    for sym, meta in metas.items():
        if sym == TARGET_BTC_SYMBOL or sym in core_set:
            continue
        row = classify_symbol_eligibility(
            sym, as_of_ms, meta, registry,
            min_history_days=min_history_days,
            liquidity_window_days=liquidity_window_days,
            min_median_notional=min_median_notional,
        )
        if row["status"] == "ELIGIBLE":
            eligible_alts.append(sym)

    target_btc_complete = btc["status"] == "ELIGIBLE"
    core_confirmation_pool_complete = all(r["status"] == "ELIGIBLE" for r in core_rows)
    dynamic_breadth_pool_complete = len(eligible_alts) >= MIN_BREADTH_ALTS
    breadth_status = "ELIGIBLE" if dynamic_breadth_pool_complete else "BREADTH_INSUFFICIENT"

    return {
        "target_btc": btc,
        "target_btc_complete": target_btc_complete,
        "core_confirmation_pool": core_rows,
        "core_confirmation_pool_complete": core_confirmation_pool_complete,
        "dynamic_breadth_pool_complete": dynamic_breadth_pool_complete,
        "dynamic_breadth_status": breadth_status,
        "eligible_alt_count": len(eligible_alts),
        "breadth_threshold_alts": MIN_BREADTH_ALTS,
        "eligible_alts_sample": sorted(eligible_alts)[:16],
    }
