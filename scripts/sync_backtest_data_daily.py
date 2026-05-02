"""RUN24 的 3m K 线日增量同步（写入 data/*_futures_3m_4y.parquet）。

- 默认合并后仅保留相对最新 bar 约 **2 年** 的 K 线（与 fetch_coin_data 磁盘保留策略一致）。
- 策略链日跑需 `strategy_chain_daily_rerun.py` + 回放目录，与 parquet 同步解耦，可排同一 cron 先后执行。
"""

import argparse
import asyncio
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from fetch_coin_data import sync_backtest_data


RUN24 = [
    "HYPE",
    "ENA",
    "NEAR",
    "TAO",
    "LINK",
    "AAVE",
    "DOGE",
    "ADA",
    "XMR",
    "SUI",
    "FET",
    "ORDI",
    "SOL",
    "ETH",
    "XRP",
    "LTC",
    "AVAX",
    "WLD",
    "BNB",
    "OP",
    "TIA",
    "RENDER",
    "BTC",
    "BCH",
]

POOL_NAME = "run24_3m_kline_pool"


def _coin_to_symbol(coin: str) -> str:
    c = str(coin).strip().upper()
    if not c:
        return ""
    if c.endswith("USDT"):
        return c
    return f"{c}USDT"


def _next_run_dt(now_utc: datetime, *, run_hour: int, run_minute: int, tz_name: str) -> datetime:
    tz = ZoneInfo(tz_name)
    now_local = now_utc.astimezone(tz)
    target_local = now_local.replace(hour=int(run_hour), minute=int(run_minute), second=0, microsecond=0)
    if target_local <= now_local:
        target_local = target_local + timedelta(days=1)
    return target_local.astimezone(timezone.utc)


def main() -> None:
    parser = argparse.ArgumentParser(description="Daily incremental sync of backtest parquet data")
    parser.add_argument("--years", type=int, default=2, help="API 拉取起点窗口（近似自然年）")
    parser.add_argument("--retention-years", type=float, default=2.0, help="合并写入后保留的年数")
    parser.add_argument("--interval", default="3m")
    parser.add_argument("--min-fresh-hours", type=float, default=6.0)
    parser.add_argument(
        "--no-trim-four-years",
        action="store_true",
        help="传给 fetch_coin_data：禁用合并后的保留裁剪（参数名保留兼容）",
    )
    parser.add_argument(
        "--coins",
        default="",
        help="Comma-separated coins, e.g. LINK,BTC. Default: RUN24 set",
    )
    parser.add_argument("--out", default="", help="Write latest report json path (default: docs/baselines/data_sync_latest.json)")
    parser.add_argument("--sync-end-utc", default="", help="Optional UTC sync cutoff in ISO format, e.g. 2026-04-27T16:00:00+00:00")
    parser.add_argument("--loop", action="store_true", help="Run continuously and execute once per day at the scheduled time")
    parser.add_argument("--tz", default="Asia/Shanghai", help="Timezone for scheduled daily run, e.g. Asia/Shanghai or UTC")
    parser.add_argument("--run-at", default="00:00", help="Daily run time in HH:MM for --loop mode (default: 00:00)")
    args = parser.parse_args()

    coins_raw = str(args.coins or "").strip()
    if coins_raw:
        coins = [c.strip().upper() for c in coins_raw.split(",") if c.strip()]
    else:
        coins = RUN24
    symbols = [s for s in (_coin_to_symbol(c) for c in coins) if s]
    run_at_raw = str(args.run_at or "00:00").strip() or "00:00"
    try:
        run_hour_s, run_minute_s = run_at_raw.split(":", 1)
        run_hour = int(run_hour_s)
        run_minute = int(run_minute_s)
        if run_hour < 0 or run_hour > 23 or run_minute < 0 or run_minute > 59:
            raise ValueError("out_of_range")
    except Exception as e:
        raise SystemExit(f"Invalid --run-at value: {run_at_raw} ({e})")

    out_latest = Path(str(args.out).strip() or "docs/baselines/data_sync_latest.json")
    out_latest.parent.mkdir(parents=True, exist_ok=True)
    sync_end_raw = str(args.sync_end_utc or "").strip()
    sync_end_ts = None
    if sync_end_raw:
        sync_end_ts = float(datetime.fromisoformat(sync_end_raw.replace("Z", "+00:00")).timestamp())

    os.environ["PYTHONDONTWRITEBYTECODE"] = "1"
    os.environ["PYTHONUNBUFFERED"] = "1"

    while True:
        stamp = datetime.now(tz=timezone.utc).strftime("%Y%m%d_%H%M%S")
        out_archive = Path(f"docs/baselines/data_sync_{stamp}.json")
        out_archive.parent.mkdir(parents=True, exist_ok=True)

        print(
            f"[DATA] Sync start: symbols={len(symbols)} interval={args.interval} years={args.years} min_fresh_hours={args.min_fresh_hours}",
            flush=True,
        )
        results = asyncio.run(
            sync_backtest_data(
                symbols,
                interval=str(args.interval),
                years=int(args.years),
                force_full=False,
                min_fresh_hours=float(args.min_fresh_hours),
                trim_four_years=(not bool(args.no_trim_four_years)),
                retention_years=float(args.retention_years),
                sync_end_ts=sync_end_ts,
            )
        )

        def _trimmed(r: dict) -> bool:
            tr = (r or {}).get("trim_retention") or (r or {}).get("trim_four_years") or {}
            return bool(tr.get("trimmed"))

        summary = {
            "generated_at_utc": datetime.now(tz=timezone.utc).isoformat(),
            "pool_name": POOL_NAME,
            "interval": str(args.interval),
            "years": int(args.years),
            "retention_years": float(args.retention_years),
            "min_fresh_hours": float(args.min_fresh_hours),
            "sync_end_utc": datetime.fromtimestamp(sync_end_ts, tz=timezone.utc).isoformat() if sync_end_ts is not None else "",
            "schedule": {
                "loop_enabled": bool(args.loop),
                "timezone": str(args.tz),
                "run_at": f"{run_hour:02d}:{run_minute:02d}",
            },
            "retention_policy": {
                "mode": "max_span_from_latest_bar",
                "retention_years": float(args.retention_years),
                "fetch_window_years": int(args.years),
            },
            "symbols": symbols,
            "coins": coins,
            "pool_size": len(symbols),
            "results": results,
            "rows_added_total": int(sum(int(r.get("rows_added", 0) or 0) for r in (results or []))),
            "skipped_total": int(sum(1 for r in (results or []) if bool(r.get("skipped")))),
            "trimmed_any": bool(any(_trimmed(r) for r in (results or []))),
        }
        payload = json.dumps(summary, ensure_ascii=False, indent=2) + "\n"
        out_archive.write_text(payload, encoding="utf-8")
        out_latest.write_text(payload, encoding="utf-8")
        print(f"[DATA] Report written: {out_archive.as_posix()}", flush=True)
        print(f"[DATA] Latest written: {out_latest.as_posix()}", flush=True)
        print(f"[DATA] rows_added_total={summary['rows_added_total']} skipped_total={summary['skipped_total']}", flush=True)

        if not bool(args.loop):
            break
        now_utc = datetime.now(tz=timezone.utc)
        next_run_utc = _next_run_dt(
            now_utc,
            run_hour=run_hour,
            run_minute=run_minute,
            tz_name=str(args.tz),
        )
        sleep_sec = max(1.0, (next_run_utc - now_utc).total_seconds())
        print(
            f"[DATA] Next scheduled sync: {next_run_utc.isoformat()} UTC "
            f"({next_run_utc.astimezone(ZoneInfo(str(args.tz))).strftime('%Y-%m-%d %H:%M:%S %Z')})",
            flush=True,
        )
        print(f"[DATA] Sleep {sleep_sec:.0f}s ...", flush=True)
        time.sleep(sleep_sec)


if __name__ == "__main__":
    main()
