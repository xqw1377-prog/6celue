#!/usr/bin/env python3
"""扫描 data/*_futures_3m_4y.parquet，对对应 USDT 合约做增量 K 线同步（调用 fetch_coin_data）。

用法（在项目根）:
  python scripts/sync_all_parquet_klines.py
  python scripts/sync_all_parquet_klines.py --min-fresh-hours 0
  python scripts/sync_all_parquet_klines.py --coins BTC,ETH

需能访问 https://fapi.binance.com；可走代理（.env 里 HTTPS_PROXY 等）。
超时可用环境变量: BINANCE_HTTP_TIMEOUT_TOTAL / CONNECT / SOCK_READ
"""

from __future__ import annotations

import argparse
import asyncio
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fetch_coin_data import sync_backtest_data  # noqa: E402

_RE = re.compile(r"^([a-z0-9]+)_futures_3m_4y\.parquet$", re.I)


def _symbols_from_data_dir(data_dir: Path) -> list[str]:
    out: list[str] = []
    if not data_dir.is_dir():
        return out
    for p in sorted(data_dir.glob("*_futures_3m_4y.parquet")):
        m = _RE.match(p.name)
        if not m:
            continue
        coin = m.group(1).upper()
        out.append(f"{coin}USDT")
    return out


async def _run(args: argparse.Namespace) -> None:
    data_dir = (ROOT / str(args.data_dir or "data")).resolve()
    coins_raw = str(args.coins or "").strip()
    if coins_raw:
        symbols = []
        for c in coins_raw.split(","):
            c = c.strip().upper()
            if not c:
                continue
            symbols.append(c if c.endswith("USDT") else f"{c}USDT")
    else:
        symbols = _symbols_from_data_dir(data_dir)
    if not symbols:
        print(f"No symbols (no *_futures_3m_4y.parquet under {data_dir})")
        return
    print(f"Sync {len(symbols)} symbols -> {data_dir}")
    await sync_backtest_data(
        symbols,
        interval="3m",
        years=int(args.years),
        force_full=bool(args.force_full),
        min_fresh_hours=float(args.min_fresh_hours),
        trim_four_years=not bool(args.no_trim_four_years),
        retention_years=float(args.retention_years),
        sync_end_ts=None,
    )
    print("Done.")


def main() -> None:
    ap = argparse.ArgumentParser(description="Incremental sync for all data/*_futures_3m_4y.parquet symbols")
    ap.add_argument("--data-dir", default="data", help="Parquet directory under project root")
    ap.add_argument("--years", type=int, default=2, help="API 拉取起点窗口（自然年近似）；合并后仍按 retention 裁盘")
    ap.add_argument("--retention-years", type=float, default=2.0, help="写入 parquet 后保留的年数（相对最新 bar）")
    ap.add_argument("--min-fresh-hours", type=float, default=0.0, help="0 = always try incremental fetch")
    ap.add_argument("--force-full", action="store_true", help="Rebuild each parquet from scratch")
    ap.add_argument("--no-trim-four-years", action="store_true", help="禁用合并后的保留裁剪（与历史参数名兼容）")
    ap.add_argument("--coins", default="", help="Optional comma list like BTC,ETH (else scan data dir)")
    args = ap.parse_args()
    asyncio.run(_run(args))


if __name__ == "__main__":
    main()
