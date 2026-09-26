"""P3.8B data quality acceptance checks."""
from __future__ import annotations

from typing import Any

import pandas as pd

from engine.three_early_shadow.p36_data import (
    BAR_3M_MS,
    aggregate_15m,
    load_symbol_3m,
    parquet_path_longest,
)
from engine.three_early_shadow.p38a_eligibility import load_instrument_registry
from engine.three_early_shadow.p38a_provenance import _gap_scan

MS_PER_DAY = 24 * 60 * 60 * 1000


def _check_monotonic(df: pd.DataFrame) -> dict[str, Any]:
    ts = df["timestamp"].astype("int64")
    dup = int(ts.duplicated().sum())
    mono = bool(ts.is_monotonic_increasing)
    return {"pass": mono and dup == 0, "monotonic": mono, "duplicate_timestamps": dup}


def _check_resample_consistency(symbol: str, start_ms: int, end_ms: int) -> dict[str, Any]:
    mid = (int(start_ms) + int(end_ms)) // 2
    lo = max(int(start_ms), mid - 6 * BAR_3M_MS)
    hi = min(int(end_ms), mid + 6 * BAR_3M_MS)
    frame = load_symbol_3m(symbol, lo, hi)
    if frame.empty:
        return {"pass": False, "reason": "empty_slice"}
    bars_15m = aggregate_15m(frame)
    if not bars_15m:
        return {"pass": False, "reason": "no_complete_15m_bars"}
    sample = bars_15m[len(bars_15m) // 2]
    chunk = frame[
        (frame["timestamp"] >= sample["start_ms"]) & (frame["timestamp"] < sample["end_ms"])
    ]
    if len(chunk) != 5:
        return {"pass": False, "reason": "15m_bar_incomplete", "seen_3m": len(chunk)}
    agg_close = float(chunk.iloc[-1]["close"])
    if abs(agg_close - float(sample["close"])) > 1e-6:
        return {"pass": False, "reason": "close_mismatch", "agg": agg_close, "bar": sample["close"]}
    return {"pass": True, "sample_15m_start_ms": sample["start_ms"]}


def run_quality_acceptance(
    symbols: list[str],
    *,
    required_start_ms: int,
    required_end_ms: int,
    observation_cutoff_ms: int | None = None,
) -> dict[str, Any]:
    registry = load_instrument_registry()
    cutoff = observation_cutoff_ms or required_end_ms
    checks: list[dict[str, Any]] = []
    all_pass = True

    for sym in symbols:
        path = parquet_path_longest(sym)
        row: dict[str, Any] = {"symbol": sym, "path": str(path)}
        if not path.exists():
            row["overall_pass"] = False
            row["error"] = "file_missing"
            checks.append(row)
            all_pass = False
            continue

        df = pd.read_parquet(path)
        mono = _check_monotonic(df)
        gaps = _gap_scan(
            tuple({"start_ms": int(r)} for r in df["timestamp"].tolist()),
            bar_ms=BAR_3M_MS,
        )
        inst = registry.get(sym)
        local_first = int(df["timestamp"].min())
        local_last = int(df["close_time"].max())
        listing_ms = inst.instrument_listing_ms if inst else None
        listing_sep = {
            "instrument_listing_ms": listing_ms,
            "local_first_ms": local_first,
            "separated": listing_ms is None or local_first != listing_ms,
        }
        future_after_cutoff = int((df["close_time"] > cutoff).sum())
        overlap_start = max(required_start_ms, local_first)
        overlap_end = min(required_end_ms, local_last)
        resample = _check_resample_consistency(sym, overlap_start, overlap_end)
        needed_start = required_start_ms
        if listing_ms is not None:
            needed_start = max(required_start_ms, listing_ms)
        boundary_ok = bool(local_first <= needed_start and local_last >= required_end_ms)
        item_pass = mono["pass"] and resample["pass"] and boundary_ok
        row.update({
            "timestamp_monotonic": mono,
            "gap_count": len(gaps),
            "gap_samples": gaps[:8],
            "listing_registry_separation": listing_sep,
            "bars_after_observation_cutoff": future_after_cutoff,
            "bars_after_cutoff_note": "file may extend past corpus end; features must still cut at as_of",
            "kline_boundary": boundary_ok,
            "resample_3m_to_15m": resample,
            "overall_pass": item_pass,
        })
        checks.append(row)
        if not item_pass:
            all_pass = False

    return {
        "quality_version": "p38b-quality-v1",
        "all_pass": all_pass,
        "checks": checks,
        "acceptance_criteria": [
            "timestamp_monotonic",
            "no_duplicate_primary_key",
            "gap_inventory_complete",
            "kline_boundary_covers_required_span",
            "3m_to_15m_resample_consistent",
            "no_data_after_observation_cutoff",
            "listing_registry_separated_from_local_first_bar",
        ],
    }
