import polars as pl
from datetime import datetime, timezone

df = pl.read_ndjson("outputs/live_feed_snapshots/20260425_212530/bars/BTCUSDT.jsonl")
print(f"Rows: {len(df)}")
ts_first = df[0, "timestamp"]
ts_last = df[-1, "timestamp"]
print(f"First: {ts_first} = {datetime.fromtimestamp(ts_first/1000, tz=timezone.utc)}")
print(f"Last: {ts_last} = {datetime.fromtimestamp(ts_last/1000, tz=timezone.utc)}")

# Target window
target_start = datetime.fromisoformat("2026-04-24T13:25:31+00:00").timestamp() * 1000
target_end = datetime.fromisoformat("2026-04-25T13:25:31+00:00").timestamp() * 1000
print(f"\nTarget window:")
print(f"Start: {target_start} = {datetime.fromtimestamp(target_start/1000, tz=timezone.utc)}")
print(f"End:   {target_end} = {datetime.fromtimestamp(target_end/1000, tz=timezone.utc)}")

# Count in window
in_window = df.filter((pl.col("timestamp") >= target_start) & (pl.col("timestamp") < target_end))
print(f"\nRows in window: {len(in_window)}")