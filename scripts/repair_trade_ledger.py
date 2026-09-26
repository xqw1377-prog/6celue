#!/usr/bin/env python3
"""Repair trades.jsonl: exchange-truth pnl/fee, quarantine bad HIST, backfill V5 fees.

Usage:
  python scripts/repair_trade_ledger.py
  python scripts/repair_trade_ledger.py --hours 12
  python scripts/repair_trade_ledger.py --all
  python scripts/repair_trade_ledger.py --dry-run
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import sys
import time
from pathlib import Path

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


def _is_hist_row(t: dict) -> bool:
    st = str(t.get("signal_type") or "").upper()
    return "HIST" in st or "SYNC" in st


async def main_async(*, hours: float | None, all_rows: bool, dry_run: bool) -> int:
    sys.path.insert(0, str(ROOT))
    from engine.live.helpers import (
        fee_usd_from_fills_for_trade,
        is_inflated_bookkeeping_pnl,
        is_implausible_hist_sync_fill,
        pnl_from_exchange_fills,
    )
    from exchange.binance_client import BinanceClient

    path = STATE / "trades.jsonl"
    if not path.exists():
        print("no trades.jsonl")
        return 1

    rows: list[dict] = []
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            rows.append(json.loads(line))
        except Exception:
            continue

    now = time.time()
    start = 0.0 if all_rows else (now - float(hours or 24) * 3600.0)

    api_key = os.environ.get("BINANCE_API_KEY", "")
    api_secret = os.environ.get("BINANCE_API_SECRET", "")
    demo = str(os.environ.get("V5_DEMO", "") or "").strip().lower() in {"1", "true", "yes", "y", "on"}
    if not api_key or not api_secret:
        print("missing api keys")
        return 2

    targets = []
    for i, t in enumerate(rows):
        ca = float(t.get("closed_at") or 0.0)
        if ca > 1_000_000_000_000:
            ca /= 1000.0
        if start > 0 and ca < start:
            continue
        targets.append(i)

    symbols = sorted({str(rows[i].get("symbol") or "").upper() for i in targets if rows[i].get("symbol")})
    fills_by_sym: dict[str, list] = {}
    async with BinanceClient(api_key=api_key, api_secret=api_secret, demo=demo) as client:
        for sym in symbols:
            try:
                start_ms = int((start or (now - 7 * 86400)) * 1000)
                fills = await client.get_user_trades(sym, limit=1000, start_time_ms=start_ms, end_time_ms=int(now * 1000))
            except Exception as e:
                print(f"[{sym}] fetch failed: {e}")
                fills = []
            fills_by_sym[sym] = fills if isinstance(fills, list) else []

    stats = {
        "hist_invalidated": 0,
        "hist_pnl_fixed": 0,
        "hist_quarantined": 0,
        "v5_fee_fixed": 0,
        "sync_marked": 0,
    }

    for i in targets:
        t = rows[i]
        sym = str(t.get("symbol") or "").upper()
        st = str(t.get("signal_type") or "").upper()
        oid = int(t.get("order_id") or 0)
        fills = fills_by_sym.get(sym) or []
        order_fills = [f for f in fills if isinstance(f, dict) and int(f.get("orderId") or 0) == oid] if oid > 0 else []

        if _is_hist_row(t) or st.startswith("V5_SYNC"):
            t["invalid_for_parity"] = True
            reason = str(t.get("invalid_reason") or "").strip()
            if "bookkeeping" not in reason and "hist" not in reason.lower():
                t["invalid_reason"] = "v5_hist_sync|bookkeeping_only"
            stats["sync_marked"] += 1

            if order_fills:
                ex_pnl, ex_fee, ex_qty, ex_exit = pnl_from_exchange_fills(order_fills)
                old_pnl = float(t.get("pnl_usd") or 0.0)
                if abs(ex_pnl - old_pnl) > 0.05:
                    t["pnl_usd"] = round(ex_pnl, 8)
                    stats["hist_pnl_fixed"] += 1
                if ex_fee > 0:
                    t["fee_usd"] = round(ex_fee, 8)
                if ex_qty > 0:
                    t["quantity"] = ex_qty
                    t["close_fill_qty"] = ex_qty
                if ex_exit > 0:
                    t["exit_price"] = ex_exit
                    t["close_fill_price"] = ex_exit
                if is_implausible_hist_sync_fill(
                    client_order_id=str(t.get("client_order_id") or ""),
                    entry_price=float(t.get("entry_price") or 0.0),
                    exit_price=float(t.get("exit_price") or 0.0),
                    realized_pnl=float(t.get("pnl_usd") or 0.0),
                ) or is_inflated_bookkeeping_pnl(
                    pnl_usd=float(t.get("pnl_usd") or 0.0),
                    entry_price=float(t.get("entry_price") or 0.0),
                    exit_price=float(t.get("exit_price") or 0.0),
                    quantity=float(t.get("quantity") or 0.0),
                ):
                    t["invalid_reason"] = "v5_hist_sync|quarantined_implausible"
                    stats["hist_quarantined"] += 1
            elif is_inflated_bookkeeping_pnl(
                pnl_usd=float(t.get("pnl_usd") or 0.0),
                entry_price=float(t.get("entry_price") or 0.0),
                exit_price=float(t.get("exit_price") or 0.0),
                quantity=float(t.get("quantity") or 0.0),
            ):
                t["invalid_reason"] = "v5_hist_sync|quarantined_no_exchange_match"
                stats["hist_quarantined"] += 1
            stats["hist_invalidated"] += 1
            continue

        if st == "V5" or (st.startswith("V5_") and "HIST" not in st and "SYNC" not in st):
            fee = fee_usd_from_fills_for_trade(
                fills,
                order_id=oid,
                client_order_id=str(t.get("client_order_id") or t.get("close_client_order_id") or ""),
                open_client_order_id=str(t.get("open_client_order_id") or ""),
            )
            if fee > float(t.get("fee_usd") or 0.0) + 0.01:
                t["fee_usd"] = round(fee, 8)
                stats["v5_fee_fixed"] += 1
            if oid > 0 and order_fills:
                ex_pnl, ex_fee, _, _ = pnl_from_exchange_fills(order_fills)
                if abs(ex_pnl) > 1e-9 and abs(float(t.get("pnl_usd") or 0.0) - ex_pnl) > max(1.0, abs(ex_pnl) * 0.05):
                    t["pnl_usd"] = round(ex_pnl, 8)
                    if ex_fee > 0:
                        t["fee_usd"] = round(max(fee, ex_fee), 8)

    print("repair stats:", stats)
    if dry_run:
        return 0

    bak = path.with_suffix(f".jsonl.bak_repair_{int(time.time())}")
    shutil.copy2(path, bak)
    with path.open("w", encoding="utf-8") as f:
        for t in rows:
            f.write(json.dumps(t, ensure_ascii=False) + "\n")
    print(f"wrote {path} backup {bak.name}")

    # Fix stale initial_balance in state.json
    state_path = STATE / "state.json"
    if state_path.exists():
        try:
            st = json.loads(state_path.read_text(encoding="utf-8"))
            bal = st.get("balance") or {}
            wallet = float(bal.get("total_balance") or 0.0)
            ini = float(bal.get("initial_balance") or 0.0)
            if wallet > 0 and (ini <= 0 or wallet > ini * 1.8):
                # use today-open wallet from equity snapshots
                from datetime import datetime, timezone, timedelta

                cst = timezone(timedelta(hours=8))
                day0 = datetime.now(cst).replace(hour=0, minute=0, second=0, microsecond=0).timestamp()
                w0 = None
                for line in (STATE / "equity_snapshots.jsonl").read_text(encoding="utf-8").splitlines():
                    o = json.loads(line)
                    ts = float(o.get("ts") or 0.0)
                    if ts >= day0:
                        w0 = float(o.get("wallet") or 0.0)
                        break
                if w0 and w0 > 0:
                    bal["initial_balance"] = w0
                    bal["equity_baseline_usd"] = w0
                    bal["equity_baseline_note"] = "repaired_from_day_open_wallet"
                    st["balance"] = bal
                    state_path.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")
                    print(f"fixed initial_balance -> {w0:.2f}")
        except Exception as e:
            print("state.json baseline fix skipped:", e)

    return 0


def main() -> int:
    _load_env()
    ap = argparse.ArgumentParser()
    ap.add_argument("--hours", type=float, default=24.0)
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--dry-run", action="store_true")
    args = ap.parse_args()
    return asyncio.run(main_async(hours=None if args.all else args.hours, all_rows=bool(args.all), dry_run=bool(args.dry_run)))


if __name__ == "__main__":
    raise SystemExit(main())
