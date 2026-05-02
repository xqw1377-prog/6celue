#!/usr/bin/env python3
"""就地裁剪 data/*_futures_3m_4y.parquet：只保留相对「最新一根 K 线」约 N 年内的数据（默认 2 年）。

用于把历史 4 年 parquet 一次裁成 2 年；之后请用 fetch_coin_data / sync_all_parquet_klines 的默认保留策略维持窗口。

用法（项目根）:
  python scripts/trim_parquet_klines_retention.py
  python scripts/trim_parquet_klines_retention.py --dry-run
  python scripts/trim_parquet_klines_retention.py --retention-years 2 --data-dir data
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

import polars as pl

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fetch_coin_data import (  # noqa: E402
    _normalize_existing_frame,
    _trim_to_disk_retention,
    _write_parquet,
)


def main() -> None:
    ap = argparse.ArgumentParser(description="Trim local *_futures_3m_4y.parquet to last N years by max timestamp")
    ap.add_argument("--data-dir", default="data", help="Directory under project root")
    ap.add_argument("--retention-years", type=float, default=2.0, help="Keep bars with timestamp >= max_ts - this span")
    ap.add_argument("--dry-run", action="store_true", help="Print stats only, do not write")
    args = ap.parse_args()

    data_dir = (ROOT / str(args.data_dir).strip()).resolve()
    if not data_dir.is_dir():
        print(f"No such directory: {data_dir}", file=sys.stderr)
        raise SystemExit(1)

    paths = sorted(data_dir.glob("*_futures_3m_4y.parquet"))
    if not paths:
        print(f"No *_futures_3m_4y.parquet under {data_dir}")
        return

    ry = float(args.retention_years or 0.0)
    if ry <= 0:
        print("--retention-years must be > 0", file=sys.stderr)
        raise SystemExit(2)

    for path in paths:
        df0 = _normalize_existing_frame(pl.read_parquet(path))
        before = int(df0.height)
        if before == 0:
            print(f"{path.name}: empty, skip")
            continue
        t0 = int(df0["timestamp"].min())
        t1 = int(df0["timestamp"].max())
        df1, meta = _trim_to_disk_retention(df0, ry)
        after = int(df1.height)
        print(
            f"{path.name}: rows {before}->{after} | "
            f"trimmed={bool(meta.get('trimmed'))} | "
            f"min_ts {t0} -> {int(df1['timestamp'].min())} | max_ts {t1}"
        )
        if args.dry_run or not meta.get("trimmed"):
            continue
        tmp = path.with_suffix(".parquet.tmp")
        _write_parquet(df1, tmp)
        tmp.replace(path)
        print(f"  wrote {path.name}")

    print("Done.")


if __name__ == "__main__":
    main()
