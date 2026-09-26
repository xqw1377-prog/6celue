"""P3.8B idempotent kline upsert with OHLCV conflict reporting."""
from __future__ import annotations

from typing import Any

import polars as pl

from fetch_coin_data import (
    DATA_DIR,
    _get_output_path,
    _normalize_existing_frame,
    _trim_to_disk_retention,
    _write_parquet,
    fetch_kline_batches,
)
from engine.three_early_shadow.p36_data import parquet_path_longest

OHLCV_COLS = ("open", "high", "low", "close", "volume")
BAR_3M_MS = 3 * 60 * 1000


def detect_conflicts(existing: pl.DataFrame, incoming: pl.DataFrame) -> list[dict[str, Any]]:
    if existing.height == 0 or incoming.height == 0:
        return []
    merged = existing.join(incoming, on="timestamp", how="inner", suffix="_new")
    conflicts = []
    for row in merged.iter_rows(named=True):
        ts = int(row["timestamp"])
        for col in OHLCV_COLS:
            old_v = float(row[col])
            new_v = float(row[f"{col}_new"])
            if abs(old_v - new_v) > 1e-9 * max(1.0, abs(old_v)):
                conflicts.append({
                    "timestamp": ts,
                    "field": col,
                    "existing": old_v,
                    "incoming": new_v,
                })
                break
    return conflicts


def missing_fetch_windows(
    existing: pl.DataFrame,
    required_start_ms: int,
    required_end_ms: int,
) -> list[tuple[int, int]]:
    """Return [start_ms, end_ms) windows that still need fetching."""
    if existing.height == 0:
        return [(int(required_start_ms), int(required_end_ms))]
    first = int(existing["timestamp"].min())
    last = int(existing["timestamp"].max())
    windows: list[tuple[int, int]] = []
    if first > required_start_ms:
        windows.append((int(required_start_ms), first))
    suffix_start = last + BAR_3M_MS
    if suffix_start < required_end_ms:
        windows.append((suffix_start, int(required_end_ms)))
    return windows


def _batch_frame(batch: list[dict]) -> pl.DataFrame:
    return pl.DataFrame(batch).select([
        pl.col("timestamp").cast(pl.Int64),
        pl.col("open").cast(pl.Float64),
        pl.col("high").cast(pl.Float64),
        pl.col("low").cast(pl.Float64),
        pl.col("close").cast(pl.Float64),
        pl.col("volume").cast(pl.Float64),
        pl.col("close_time").cast(pl.Int64),
        pl.col("quote_volume").cast(pl.Float64),
        pl.col("trades").cast(pl.Int64),
    ])


def _merge_keep_existing(existing: pl.DataFrame, incoming: pl.DataFrame) -> tuple[pl.DataFrame, list[dict[str, Any]]]:
    if existing.height == 0:
        merged = incoming.unique(subset=["timestamp"], keep="first").sort("timestamp") if incoming.height else incoming
        return merged, []
    if incoming.height == 0:
        return existing, []
    conflicts = detect_conflicts(existing, incoming)
    conflict_ts = {c["timestamp"] for c in conflicts}
    safe = incoming.filter(~pl.col("timestamp").is_in(list(conflict_ts))) if conflict_ts else incoming
    merged = pl.concat([existing, safe], how="vertical").unique(subset=["timestamp"], keep="first").sort("timestamp")
    return merged, conflicts


async def run_backfill_batch(
    manifest_entries: list[dict[str, Any]],
    *,
    priority_round: int | None = 1,
    interval: str = "3m",
    years_label: int = 4,
    retention_years: float = 4.0,
    trim: bool = False,
) -> list[dict[str, Any]]:
    from exchange.binance_client import BinanceClient

    pool = [
        e for e in manifest_entries
        if e.get("repair_reason") != ["none"]
        and (priority_round is None or e.get("priority_round") == priority_round)
    ]
    results: list[dict[str, Any]] = []

    async with BinanceClient(testnet=False) as client:
        for entry in pool:
            sym = entry["instrument"]
            required_start = int(entry["required_start"])
            required_end = int(entry["required_end"])

            alt_path = parquet_path_longest(sym)
            out_path = _get_output_path(sym, interval, years_label)
            target_path = alt_path if alt_path.exists() else out_path

            existing_df = pl.DataFrame()
            if target_path.exists():
                existing_df = _normalize_existing_frame(pl.read_parquet(target_path))

            windows = missing_fetch_windows(existing_df, required_start, required_end)
            new_frames: list[pl.DataFrame] = []
            for start_ms, end_ms in windows:
                async for batch in fetch_kline_batches(
                    client, sym, interval, start_ms / 1000.0, end_ms / 1000.0,
                ):
                    new_frames.append(_batch_frame(batch))

            incoming = pl.concat(new_frames, how="vertical") if new_frames else pl.DataFrame()
            merged, conflicts = _merge_keep_existing(existing_df, incoming)
            trim_meta = {"trimmed": False}
            if trim and merged.height > 0:
                merged, trim_meta = _trim_to_disk_retention(merged, retention_years)
            DATA_DIR.mkdir(parents=True, exist_ok=True)
            if merged.height > 0:
                _write_parquet(merged, target_path)
            results.append({
                "symbol": sym,
                "path": str(target_path),
                "rows_before": int(existing_df.height),
                "rows_after": int(merged.height),
                "rows_added": int(merged.height - existing_df.height),
                "fetch_windows": [
                    {"start_ms": a, "end_ms": b} for a, b in windows
                ],
                "conflict_count": len(conflicts),
                "conflicts_sample": conflicts[:16],
                "conflict_policy": "preserve_existing_no_silent_overwrite",
                "data_layer_role": entry.get("data_layer_role"),
                "trim": trim_meta,
            })
    return results
