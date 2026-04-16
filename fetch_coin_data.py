#!/usr/bin/env python3
"""Download historical klines for backtesting.

Usage:
    python fetch_coin_data.py --symbols ADAUSDT DOTUSDT LINKUSDT LTCUSDT --years 4 --interval 3m
"""

import argparse
import asyncio
import time
import traceback
from pathlib import Path

import polars as pl
import pyarrow as pa
import pyarrow.parquet as pq

ROOT = Path(__file__).resolve().parent
DATA_DIR = ROOT / "data"

DEFAULT_SYMBOLS = [
    "ADAUSDT",
    "DOTUSDT",
    "LINKUSDT",
    "LTCUSDT",
    "ZECUSDT",
    "ENJUSDT",
    "AVAXUSDT",
]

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


async def fetch_kline_batches(client, symbol, interval, start_ts, end_ts):
    """Fetch klines in batches (streaming)."""
    current_start = int(start_ts * 1000)
    end_time = int(end_ts * 1000)
    fetched = 0

    while current_start < end_time:
        klines = await client.get_klines(
            symbol,
            interval=interval,
            limit=1500,
            startTime=current_start,
            endTime=end_time,
        )
        if not klines:
            break

        fetched += len(klines)
        current_start = int(klines[-1]["timestamp"]) + 180000  # 3 minutes
        latest = int(klines[-1]["timestamp"])
        print(f"  Fetched {fetched} klines, latest: {latest}")
        yield klines

        await asyncio.sleep(0.5)


async def main():
    from exchange.binance_client import BinanceClient

    parser = argparse.ArgumentParser(description="Download Binance klines and write parquet for backtesting")
    parser.add_argument("--symbols", nargs="+", default=DEFAULT_SYMBOLS, help="Symbols like ADAUSDT")
    parser.add_argument("--interval", default="3m", help="Kline interval, e.g. 3m")
    parser.add_argument("--years", type=int, default=4, help="How many years of history to fetch")
    args = parser.parse_args()

    symbols = [s.upper() for s in (args.symbols or [])]
    interval = str(args.interval)
    years = int(args.years)

    async with BinanceClient(testnet=False) as client:
        now = time.time()
        start = now - (years * 365 * 24 * 60 * 60)

        DATA_DIR.mkdir(parents=True, exist_ok=True)

        for symbol in symbols:
            print(f"\n=== Fetching {symbol} ({years} years, interval={interval}) ===")

            coin = symbol.replace("USDT", "").lower()
            filename = f"{coin}_futures_3m_{years}y.parquet"
            out_path = DATA_DIR / filename

            writer: pq.ParquetWriter | None = None
            total_rows = 0
            try:
                async for batch in fetch_kline_batches(client, symbol, interval, start, now):
                    df = pl.DataFrame(batch)
                    df = df.select([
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
                    table = pa.Table.from_pydict(df.to_dict(as_series=False), schema=KLINE_SCHEMA)
                    if writer is None:
                        writer = pq.ParquetWriter(out_path, KLINE_SCHEMA)
                    writer.write_table(table)
                    total_rows += df.height
            except Exception:
                print(f"Error while fetching {symbol}:")
                traceback.print_exc()
                continue
            finally:
                if writer is not None:
                    writer.close()

            if total_rows > 0:
                print(f"Saved {total_rows} rows to {out_path}")
            else:
                print(f"No data for {symbol}")

        print("\nDone!")


if __name__ == "__main__":
    asyncio.run(main())