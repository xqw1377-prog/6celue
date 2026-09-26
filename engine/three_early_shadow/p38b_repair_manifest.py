"""P3.8B frozen repair manifest — required spans per instrument."""
from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd

from engine.coin_registry import DEFAULT_SYMBOLS_ORDER
from engine.three_early_shadow.p36_data import parquet_path_longest, symbol_span_ms
from engine.three_early_shadow.p38a_eligibility import (
    CORE_CONFIRMATION_SYMBOLS,
    TARGET_BTC_SYMBOL,
)
from engine.three_early_shadow.p38b_sync_audit import audit_sync_script

ROOT = Path(__file__).resolve().parents[2]
MS_PER_DAY = 24 * 60 * 60 * 1000
PRESSURE_LOOKBACK_MS = 10 * MS_PER_DAY


def _iso(ms: int) -> str:
    return datetime.fromtimestamp(ms / 1000, tz=timezone.utc).isoformat().replace("+00:00", "Z")


def _existing_range(symbol: str) -> dict[str, Any]:
    path = parquet_path_longest(symbol)
    if not path.exists():
        return {"path": str(path), "first_ms": None, "last_ms": None, "bar_count": 0}
    try:
        df = pd.read_parquet(path, columns=["timestamp", "close_time"])
        if df.empty:
            return {"path": str(path), "first_ms": None, "last_ms": None, "bar_count": 0}
        return {
            "path": str(path),
            "first_ms": int(df["timestamp"].min()),
            "last_ms": int(df["close_time"].max()),
            "bar_count": len(df),
        }
    except Exception as exc:
        return {"path": str(path), "error": str(exc), "first_ms": None, "last_ms": None, "bar_count": 0}


def _role(symbol: str) -> str:
    if symbol == TARGET_BTC_SYMBOL:
        return "target_btc"
    if symbol in CORE_CONFIRMATION_SYMBOLS:
        return "core_confirmation"
    return "dynamic_breadth_candidate"


def build_repair_manifest(
    macro_gap_rows: list[dict[str, Any]],
    *,
    min_history_days: int = 90,
    liquidity_window_days: int = 30,
    span_end_ms: int | None = None,
) -> dict[str, Any]:
    audit = audit_sync_script()
    as_ofs = [int(r["as_of_ms"]) for r in macro_gap_rows if r.get("as_of_ms")]
    ends = [int(r["end_ms"]) for r in macro_gap_rows if r.get("end_ms")]
    if not as_ofs:
        raise ValueError("macro_gap_rows must include as_of_ms")
    earliest_as_of = min(as_ofs)
    latest_end = max(ends) if ends else max(as_ofs)
    required_end = span_end_ms or latest_end
    warmup_start = earliest_as_of - (min_history_days + liquidity_window_days) * MS_PER_DAY - PRESSURE_LOOKBACK_MS
    required_start = warmup_start
    interval_ms = 3 * 60 * 1000
    expected_bars = int((required_end - required_start) // interval_ms) + 1

    symbols = list(DEFAULT_SYMBOLS_ORDER)
    rows: list[dict[str, Any]] = []
    for sym in symbols:
        existing = _existing_range(sym)
        role = _role(sym)
        repair_reasons: list[str] = []
        if existing["first_ms"] is None:
            repair_reasons.append("SOURCE_HISTORY_MISSING")
        elif existing["first_ms"] > required_start:
            repair_reasons.append("local_start_after_warmup_start")
        if existing["last_ms"] is None or existing["last_ms"] < required_end:
            repair_reasons.append("local_end_before_required_end")

        rows.append({
            "exchange": audit["exchange"],
            "instrument": sym,
            "contract_type": audit["contract_type"],
            "timeframe": audit["default_interval"],
            "required_start": required_start,
            "required_start_utc": _iso(required_start),
            "required_end": required_end,
            "required_end_utc": _iso(required_end),
            "warmup_start": warmup_start,
            "warmup_start_utc": _iso(warmup_start),
            "source": "binance_fapi_klines",
            "expected_bar_count": expected_bars,
            "existing_range": existing,
            "repair_reason": repair_reasons or ["none"],
            "data_layer_role": role,
            "priority_round": (
                1 if role in {"target_btc", "core_confirmation"} and repair_reasons else
                2 if role == "dynamic_breadth_candidate" and repair_reasons else 3
            ),
        })

    payload = json.dumps(rows, sort_keys=True, default=str)
    return {
        "manifest_version": "p38b-repair-manifest-v1",
        "frozen_at_generation": True,
        "sync_audit": audit,
        "corpus_bounds": {
            "earliest_macro_as_of_ms": earliest_as_of,
            "earliest_macro_as_of_utc": _iso(earliest_as_of),
            "latest_macro_end_ms": latest_end,
            "required_start_ms": required_start,
            "required_end_ms": required_end,
            "min_history_days": min_history_days,
            "liquidity_window_days": liquidity_window_days,
            "pressure_lookback_days": 10,
        },
        "dynamic_breadth_policy": {
            "min_alts": 4,
            "exclude_from_alt_count": list(CORE_CONFIRMATION_SYMBOLS) + [TARGET_BTC_SYMBOL],
            "candidate_universe": "DEFAULT_SYMBOLS_ORDER preregistered",
            "no_cherry_pick": True,
        },
        "entries": rows,
        "priority_round_1_symbols": [
            r["instrument"] for r in rows if r["priority_round"] == 1
        ],
        "manifest_sha256_inputs": payload[:256] + "...",
    }
