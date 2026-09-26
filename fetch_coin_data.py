#!/usr/bin/env python3
"""Download historical klines for backtesting.

增量写入本地 parquet；默认在每次同步合并后，若跨度超过 **约 2 年**（按最新 bar 的毫秒时间戳回推
`365.25*2` 天），则丢弃更早的 K 线，使本地文件只保留最近约 2 年窗口（文件名仍可为 `*_3m_4y.parquet`）。

Usage:
    python fetch_coin_data.py --symbols ADAUSDT DOTUSDT LINKUSDT LTCUSDT --years 2 --interval 3m
"""

import argparse
import asyncio
import json
import os
import time
import traceback
from pathlib import Path

import polars as pl
import pyarrow as pa
import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"
SYNC_STATUS_PATH = DATA_DIR / "sync_status.json"
try:
    from dotenv import load_dotenv

    load_dotenv(ROOT / ".env")
except Exception:
    pass

from engine.coin_registry import sync_default_symbols

DEFAULT_SYMBOLS = sync_default_symbols()

KLINE_SCHEMA = pa.schema([
    ("timestamp", pa.int64()),
    ("open", pa.float64()),
    ("high", pa.float64()),
    ("low", pa.float64()),
    ("close", pa.float64()),
    ("volume", pa.float64()),
    ("close_time", pa.int64()),
    ("quote_volume", pa.float64()),
    ("trades", pa.int64()),
])

INTERVAL_TO_MS = {
    "3m": 3 * 60 * 1000,
}

_MS_PER_DAY = 86_400_000


def _retention_span_ms(retention_years: float) -> int:
    return int(float(retention_years) * 365.25 * 24 * 60 * 60 * 1000)


def _trim_to_disk_retention(df: pl.DataFrame, retention_years: float) -> tuple[pl.DataFrame, dict]:
    """保留「最新一根 K 线」起向前 `retention_years`（按 365.25 天/年换算）内的行，丢弃更早数据。"""
    if df.height == 0 or retention_years <= 0:
        return df, {"trimmed": False, "reason": "empty_or_disabled"}
    max_span_ms = _retention_span_ms(retention_years)
    min_ts = int(df["timestamp"].min())
    max_ts = int(df["timestamp"].max())
    span = max_ts - min_ts
    if span <= max_span_ms:
        return df, {
            "trimmed": False,
            "span_ms": span,
            "span_days": round(span / _MS_PER_DAY, 2),
            "retention_years": float(retention_years),
        }
    cutoff = max_ts - max_span_ms
    trimmed = df.filter(pl.col("timestamp") >= int(cutoff))
    if trimmed.height == df.height or trimmed.height == 0:
        return df, {"trimmed": False, "reason": "trim_would_empty_or_noop", "span_ms": span}
    removed = int(df.height - trimmed.height)
    return trimmed, {
        "trimmed": True,
        "removed_rows": removed,
        "old_min_ts": min_ts,
        "new_min_ts": int(trimmed["timestamp"].min()),
        "max_ts": max_ts,
        "cutoff_ts": int(cutoff),
        "retention_years": float(retention_years),
        "span_ms_before": span,
    }


def _normalize_symbol(symbol: str) -> str:
    return str(symbol or "").upper().strip()


def _get_output_path(symbol: str, interval: str, years: int) -> Path:
    coin = _normalize_symbol(symbol).replace("USDT", "").lower()
    return DATA_DIR / f"{coin}_futures_{interval}_{years}y.parquet"


def _read_sync_status() -> dict:
    if not SYNC_STATUS_PATH.exists():
        return {}
    try:
        return json.loads(SYNC_STATUS_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}


def _write_sync_status(status: dict) -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    SYNC_STATUS_PATH.write_text(json.dumps(status, ensure_ascii=False, indent=2), encoding="utf-8")


def _latest_timestamp_ms(path: Path) -> int:
    if not path.exists():
        return 0
    try:
        scan = pl.scan_parquet(str(path))
        columns = scan.collect_schema().names()
        ts_col = "timestamp" if "timestamp" in columns else "open_time" if "open_time" in columns else None
        if ts_col is None:
            return 0
        result = scan.select(pl.max(ts_col).alias("max_ts")).collect()
        if result.height == 0:
            return 0
        return int(result[0, "max_ts"] or 0)
    except Exception:
        return 0


def _batch_to_frame(batch: list[dict]) -> pl.DataFrame:
    df = pl.DataFrame(batch)
    return df.select([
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


def _write_parquet(df: pl.DataFrame, out_path: Path) -> None:
    table = pa.Table.from_pydict(df.to_dict(as_series=False), schema=KLINE_SCHEMA)
    pq.write_table(table, out_path)


def _normalize_existing_frame(df: pl.DataFrame) -> pl.DataFrame:
    columns = set(df.columns)
    if "timestamp" not in columns and "open_time" in columns:
        df = df.rename({"open_time": "timestamp"})
    if "close_time" not in columns:
        if "timestamp" in df.columns:
            df = df.with_columns((pl.col("timestamp") + INTERVAL_TO_MS["3m"]).alias("close_time"))
        else:
            df = df.with_columns(pl.lit(0).cast(pl.Int64).alias("close_time"))
    if "quote_volume" not in columns:
        df = df.with_columns(pl.lit(0.0).cast(pl.Float64).alias("quote_volume"))
    if "trades" not in columns:
        df = df.with_columns(pl.lit(0).cast(pl.Int64).alias("trades"))
    return df.select([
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


async def sync_symbol_data(
    client,
    symbol: str,
    *,
    interval: str = "3m",
    years: int = 2,
    force_full: bool = False,
    min_fresh_hours: float = 18.0,
    trim_four_years: bool = True,
    retention_years: float = 2.0,
    sync_end_ts: float | None = None,
) -> dict:
    symbol = _normalize_symbol(symbol)
    interval_ms = INTERVAL_TO_MS.get(interval)
    if interval_ms is None:
        raise ValueError(f"Unsupported interval: {interval}")

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    out_path = _get_output_path(symbol, interval, years)
    status = _read_sync_status()

    now = time.time()
    sync_end = float(sync_end_ts) if sync_end_ts is not None else float(now)
    if sync_end <= 0:
        raise ValueError("sync_end_ts must be > 0 when provided")
    sync_end = min(float(now), float(sync_end))
    start = sync_end - (years * 365 * 24 * 60 * 60)
    latest_ts_ms = 0 if force_full else _latest_timestamp_ms(out_path)
    latest_age_hours = (sync_end - latest_ts_ms / 1000.0) / 3600.0 if latest_ts_ms > 0 else None

    if latest_ts_ms > 0 and latest_age_hours is not None and latest_age_hours <= min_fresh_hours and not force_full:
        status[symbol] = {
            "file": out_path.name,
            "interval": interval,
            "years": years,
            "last_bar_at_ms": latest_ts_ms,
            "last_bar_at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(latest_ts_ms / 1000.0)),
            "last_sync_at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)),
            "sync_end_ts": sync_end,
            "sync_end_at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(sync_end)),
            "mode": "skip_fresh",
        }
        _write_sync_status(status)
        print(f"[{symbol}] Skip sync: latest bar age {latest_age_hours:.1f}h <= {min_fresh_hours:.1f}h")
        skip_trim = {"trimmed": False, "skipped": True}
        return {
            "symbol": symbol,
            "rows_added": 0,
            "skipped": True,
            "path": str(out_path),
            "trim_retention": skip_trim,
            "trim_four_years": skip_trim,
        }

    fetch_start = start if force_full or latest_ts_ms <= 0 else max(start, (latest_ts_ms + interval_ms) / 1000.0)
    new_frames: list[pl.DataFrame] = []
    fetched_rows = 0

    print(
        f"\n=== Syncing {symbol} ({'full' if force_full or latest_ts_ms <= 0 else 'incremental'}, interval={interval}, sync_end={time.strftime('%Y-%m-%d %H:%M:%S', time.localtime(sync_end))}) ==="
    )
    async for batch in fetch_kline_batches(client, symbol, interval, fetch_start, sync_end):
        df = _batch_to_frame(batch)
        if latest_ts_ms > 0 and not force_full:
            df = df.filter(pl.col("timestamp") > latest_ts_ms)
        if df.height == 0:
            continue
        fetched_rows += df.height
        new_frames.append(df)

    if force_full or latest_ts_ms <= 0 or not out_path.exists():
        if new_frames:
            merged_df = pl.concat(new_frames, how="vertical")
        else:
            merged_df = pl.DataFrame(schema={name: pl.Int64 if name in {"timestamp", "close_time", "trades"} else pl.Float64 for name in KLINE_SCHEMA.names})
    else:
        existing_df = _normalize_existing_frame(pl.read_parquet(out_path))
        merged_df = existing_df if not new_frames else pl.concat([existing_df, *new_frames], how="vertical")

    trim_meta: dict = {"trimmed": False}
    if merged_df.height > 0:
        merged_df = merged_df.unique(subset=["timestamp"], keep="last").sort("timestamp")
        if bool(trim_four_years):
            merged_df, trim_meta = _trim_to_disk_retention(merged_df, float(retention_years))
            if trim_meta.get("trimmed"):
                print(
                    f"[{symbol}] retention={retention_years}y: trimmed old bars, "
                    f"removed_rows={trim_meta.get('removed_rows')}"
                )
        _write_parquet(merged_df, out_path)
        latest_bar_ms = int(merged_df[merged_df.height - 1, "timestamp"])
    else:
        latest_bar_ms = latest_ts_ms

    status[symbol] = {
        "file": out_path.name,
        "interval": interval,
        "years": years,
        "last_bar_at_ms": latest_bar_ms,
        "last_bar_at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(latest_bar_ms / 1000.0)) if latest_bar_ms else "",
        "last_sync_at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(now)),
        "sync_end_ts": sync_end,
        "sync_end_at": time.strftime("%Y-%m-%d %H:%M:%S", time.localtime(sync_end)),
        "mode": "full" if force_full or latest_ts_ms <= 0 else "incremental",
        "trim_retention": trim_meta,
        "trim_four_years": trim_meta,
    }
    _write_sync_status(status)

    print(f"[{symbol}] Sync done: +{fetched_rows} rows -> {out_path.name}")
    return {
        "symbol": symbol,
        "rows_added": fetched_rows,
        "skipped": False,
        "path": str(out_path),
        "trim_retention": trim_meta,
        "trim_four_years": trim_meta,
    }


async def sync_backtest_data(
    symbols: list[str],
    *,
    interval: str = "3m",
    years: int = 2,
    force_full: bool = False,
    min_fresh_hours: float = 18.0,
    trim_four_years: bool = True,
    retention_years: float = 2.0,
    sync_end_ts: float | None = None,
) -> list[dict]:
    from exchange.binance_client import BinanceClient

    results: list[dict] = []
    async with BinanceClient(testnet=False) as client:
        for symbol in [_normalize_symbol(s) for s in (symbols or [])]:
            try:
                result = await sync_symbol_data(
                    client,
                    symbol,
                    interval=interval,
                    years=years,
                    force_full=force_full,
                    min_fresh_hours=min_fresh_hours,
                    trim_four_years=trim_four_years,
                    retention_years=float(retention_years),
                    sync_end_ts=sync_end_ts,
                )
                results.append(result)
            except Exception:
                print(f"Error while syncing {symbol}:")
                traceback.print_exc()
    return results


async def fetch_kline_batches(client, symbol, interval, start_ts, end_ts):
    """Fetch klines in batches (streaming).含网络抖动时的退避重试。"""
    current_start = int(start_ts * 1000)
    end_time = int(end_ts * 1000)
    fetched = 0
    max_attempts = 6
    base_delay = 1.25

    while current_start < end_time:
        klines: list[dict] | None = None
        last_err: BaseException | None = None
        for attempt in range(max_attempts):
            try:
                klines = await client.get_klines(
                    symbol,
                    interval=interval,
                    limit=1500,
                    startTime=current_start,
                    endTime=end_time,
                )
                last_err = None
                break
            except BaseException as e:
                last_err = e
                if attempt + 1 >= max_attempts:
                    raise
                delay = base_delay * (2**attempt)
                print(f"  [WARN] {symbol} get_klines retry {attempt + 1}/{max_attempts} in {delay:.1f}s: {e}")
                await asyncio.sleep(delay)
        if last_err is not None:
            raise last_err
        if not klines:
            break

        fetched += len(klines)
        current_start = int(klines[-1]["timestamp"]) + 180000  # 3 minutes
        latest = int(klines[-1]["timestamp"])
        print(f"  Fetched {fetched} klines, latest: {latest}")
        yield klines

        await asyncio.sleep(0.5)


async def main():
    parser = argparse.ArgumentParser(description="Download Binance klines and write parquet for backtesting")
    parser.add_argument("--symbols", nargs="+", default=DEFAULT_SYMBOLS, help="Symbols like ADAUSDT")
    parser.add_argument("--interval", default="3m", help="Kline interval, e.g. 3m")
    parser.add_argument("--years", type=int, default=2, help="How many years of history to fetch from API (rolling start window)")
    parser.add_argument("--force-full", action="store_true", help="Rebuild local parquet files from scratch")
    parser.add_argument("--min-fresh-hours", type=float, default=18.0, help="Skip symbols whose latest bar is newer than this threshold")
    parser.add_argument("--sync-end-utc", default="", help="Optional UTC sync cutoff in ISO format, e.g. 2026-04-28T00:00:00+00:00")
    parser.add_argument(
        "--no-trim-four-years",
        action="store_true",
        help="禁用合并后的磁盘保留裁剪（默认启用：仅保留相对最新 bar 约 2 年数据）",
    )
    parser.add_argument(
        "--retention-years",
        type=float,
        default=2.0,
        help="合并写入 parquet 后保留的年数（相对最新 timestamp，默认 2）",
    )
    args = parser.parse_args()

    symbols = [s.upper() for s in (args.symbols or [])]
    interval = str(args.interval)
    years = int(args.years)
    sync_end_ts = None
    if str(args.sync_end_utc or "").strip():
        raw = str(args.sync_end_utc).strip().replace("Z", "+00:00")
        sync_end_ts = float(__import__("datetime").datetime.fromisoformat(raw).timestamp())

    await sync_backtest_data(
        symbols,
        interval=interval,
        years=years,
        force_full=bool(args.force_full),
        min_fresh_hours=float(args.min_fresh_hours),
        trim_four_years=(not bool(args.no_trim_four_years)),
        retention_years=float(getattr(args, "retention_years", 2.0) or 2.0),
        sync_end_ts=sync_end_ts,
    )

    print("\nDone!")


if __name__ == "__main__":
    asyncio.run(main())
