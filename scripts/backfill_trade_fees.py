#!/usr/bin/env python3
"""Backfill fee_usd on trades.jsonl from Binance userTrades (open+close round-trip).

Usage:
  python scripts/backfill_trade_fees.py
  python scripts/backfill_trade_fees.py --day 2026-08-22
  python scripts/backfill_trade_fees.py --all-missing
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

CST = timezone(timedelta(hours=8))
ROOT = Path(__file__).resolve().parent.parent
STATE = ROOT / "state_live"


def _load_env() -> None:
    env_path = ROOT / ".env"
    if not env_path.exists():
        return
    for line in env_path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if line.startswith("\ufeff"):
            line = line.lstrip("\ufeff")
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        k = k.strip()
        if k and k not in os.environ:
            os.environ[k] = v.strip()


def _day_start_ts(day: str | None) -> float:
    if day:
        return datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=CST).timestamp()
    now = datetime.now(CST)
    return now.replace(hour=0, minute=0, second=0, microsecond=0).timestamp()


async def main_async(*, day: str | None, all_missing: bool, dry_run: bool) -> int:
    sys.path.insert(0, str(ROOT))
    from engine.live.helpers import fee_usd_from_fills_for_trade
    from exchange.binance_client import BinanceClient

    path = STATE / "trades.jsonl"
    if not path.exists():
        print("no trades.jsonl")
        return 1
    rows = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rows.append(json.loads(line))
        except Exception:
            continue

    start_ts = 0.0 if all_missing else _day_start_ts(day)
    targets = []
    for i, t in enumerate(rows):
        ca = float(t.get("closed_at") or 0.0)
        if ca > 1_000_000_000_000:
            ca = ca / 1000.0
        if start_ts > 0 and ca < start_ts:
            continue
        fee = float(t.get("fee_usd") or 0.0)
        if fee > 0.01 and not all_missing:
            # still allow refresh if explicitly all-missing only skips; default refresh zero fees
            continue
        if fee > 0.01:
            continue
        targets.append(i)

    if not targets:
        print("nothing to backfill")
        return 0

    symbols = sorted({str(rows[i].get("symbol") or "").upper() for i in targets if rows[i].get("symbol")})
    api_key = os.environ.get("BINANCE_API_KEY", "")
    api_secret = os.environ.get("BINANCE_API_SECRET", "")
    demo = str(os.environ.get("V5_DEMO", "") or "").strip().lower() in {"1", "true", "yes", "y", "on"}
    if not api_key or not api_secret:
        print("missing api keys")
        return 2

    fills_by_sym: dict[str, list] = {}
    async with BinanceClient(api_key=api_key, api_secret=api_secret, demo=demo) as client:
        for sym in symbols:
            try:
                # pull enough history for the day
                start_ms = int(start_ts * 1000) if start_ts > 0 else int((time.time() - 7 * 86400) * 1000)
                end_ms = int(time.time() * 1000)
                fills = await client.get_user_trades(
                    sym, limit=1000, start_time_ms=start_ms, end_time_ms=end_ms
                )
            except Exception as e:
                print(f"[{sym}] fetch failed: {e}")
                fills = []
            fills_by_sym[sym] = fills if isinstance(fills, list) else []
            print(f"[{sym}] fills={len(fills_by_sym[sym])}")

    updated = 0
    for i in targets:
        t = rows[i]
        sym = str(t.get("symbol") or "").upper()
        fee = fee_usd_from_fills_for_trade(
            fills_by_sym.get(sym) or [],
            order_id=int(t.get("order_id") or 0),
            client_order_id=str(t.get("client_order_id") or t.get("close_client_order_id") or ""),
            open_client_order_id=str(t.get("open_client_order_id") or ""),
            open_order_id=0,
        )
        if fee <= 0:
            continue
        old = float(t.get("fee_usd") or 0.0)
        t["fee_usd"] = round(float(fee), 8)
        updated += 1
        pnl = float(t.get("pnl_usd") or 0.0)
        print(
            f"  {sym} oid={t.get('order_id')} fee {old:.4f}->{fee:.4f} "
            f"gross={pnl:.2f} net={pnl-fee:.2f}"
        )

    print(f"updated={updated}/{len(targets)}")
    if dry_run or updated <= 0:
        return 0

    bak = path.with_suffix(f".jsonl.bak_fee_{int(time.time())}")
    shutil.copy2(path, bak)
    with path.open("w", encoding="utf-8") as f:
        for t in rows:
            f.write(json.dumps(t, ensure_ascii=False) + "\n")
    print(f"wrote {path} (backup {bak.name})")
    return 0


def main() -> int:
    _load_env()
    ap = argparse.ArgumentParser()
    ap.add_argument("--day", default="")
    ap.add_argument("--all-missing", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    return asyncio.run(
        main_async(
            day=str(args.day or "").strip() or None,
            all_missing=bool(args.all_missing),
            dry_run=bool(args.dry_run),
        )
    )


if __name__ == "__main__":
    raise SystemExit(main())
