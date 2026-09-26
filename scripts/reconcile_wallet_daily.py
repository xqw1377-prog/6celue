#!/usr/bin/env python3
"""Reconcile local day books to Binance wallet (income truth).

Usage:
  python scripts/reconcile_wallet_daily.py
  python scripts/reconcile_wallet_daily.py --day 2026-08-21
  python scripts/reconcile_wallet_daily.py --no-exchange   # snapshots + local only

Writes:
  state_live/wallet_day_ledger.json
  state_live/wallet_day_ledger.jsonl (append summary)
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path

CST = timezone(timedelta(hours=8))
ROOT = Path(__file__).resolve().parent.parent
STATE_DIR = ROOT / "state_live"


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


def _day_bounds(day: str | None) -> tuple[int, int, str]:
    sys.path.insert(0, str(ROOT))
    from engine.wallet_ledger import local_day_bounds_ms

    if not day:
        return local_day_bounds_ms()
    start = datetime.strptime(day, "%Y-%m-%d").replace(tzinfo=CST)
    end = start + timedelta(days=1)
    return int(start.timestamp() * 1000), int(end.timestamp() * 1000) - 1, day


def _universe_symbols() -> list[str]:
    raw = str(os.environ.get("V5_SYMBOLS") or os.environ.get("SYMBOLS") or "").strip()
    if raw:
        return [s.strip().upper() for s in raw.replace(";", ",").split(",") if s.strip()]
    # fallback: from live agents / allow list
    allow = STATE_DIR / "open_allow_symbols.json"
    if allow.exists():
        try:
            obj = json.loads(allow.read_text(encoding="utf-8"))
            syms = obj.get("symbols") if isinstance(obj, dict) else None
            if isinstance(syms, list) and syms:
                return [str(s).upper() for s in syms if s]
        except Exception:
            pass
    return []


async def _run(*, day: str | None, no_exchange: bool, with_fills: bool) -> dict:
    sys.path.insert(0, str(ROOT))
    from engine.wallet_ledger import (
        build_day_ledger,
        fetch_day_income,
        fetch_day_user_trades,
        load_jsonl,
        write_ledger,
        match_local_vs_exchange,
    )

    start_ms, end_ms, day_s = _day_bounds(day)
    equity = load_jsonl(STATE_DIR / "equity_snapshots.jsonl")
    local_trades = load_jsonl(STATE_DIR / "trades.jsonl")
    income_rows: list[dict] = []
    fills: list[dict] = []

    if not no_exchange:
        from exchange.binance_client import BinanceClient

        api_key = os.environ.get("BINANCE_API_KEY", "")
        api_secret = os.environ.get("BINANCE_API_SECRET", "")
        demo = str(os.environ.get("V5_DEMO", "") or "").strip().lower() in {"1", "true", "yes", "y", "on"}
        if not api_key or not api_secret:
            raise SystemExit("missing BINANCE_API_KEY / BINANCE_API_SECRET")
        async with BinanceClient(api_key=api_key, api_secret=api_secret, demo=demo) as client:
            income_rows = await fetch_day_income(client, start_ms=start_ms, end_ms=end_ms)
            if with_fills:
                syms = _universe_symbols()
                if syms:
                    fills = await fetch_day_user_trades(client, syms, start_ms=start_ms, end_ms=end_ms)

    ledger = build_day_ledger(
        income_rows=income_rows,
        equity_snaps=equity,
        local_trades=local_trades,
        start_ms=start_ms,
        end_ms=end_ms,
        day=day_s,
    )
    if fills or local_trades:
        ledger["trade_match"] = match_local_vs_exchange(
            local_trades=local_trades,
            income_rows=income_rows,
            fills=fills,
            start_ms=start_ms,
            end_ms=end_ms,
        )
    out = STATE_DIR / "wallet_day_ledger.json"
    write_ledger(out, ledger)
    return ledger


def _print_summary(ledger: dict) -> None:
    recon = ledger.get("recon") or {}
    inc = ledger.get("exchange_income") or {}
    print(f"day={ledger.get('day')} tz={ledger.get('tz')}")
    print(
        f"wallet_delta={recon.get('wallet_delta')}  "
        f"income_total={recon.get('income_total')}  "
        f"residual={recon.get('residual_wallet_minus_income')}  "
        f"aligned={recon.get('aligned')}"
    )
    print(
        f"  realized={inc.get('realized_pnl')}  "
        f"commission={inc.get('commission')}  "
        f"funding={inc.get('funding')}  "
        f"transfer={inc.get('transfer')}"
    )
    by_type = inc.get("by_type") or {}
    if by_type:
        print("  by_type:", ", ".join(f"{k}={v}" for k, v in by_type.items()))
    print(
        f"  strategy_local_pnl={ledger.get('strategy_local_pnl')} "
        f"n={ledger.get('strategy_local_n')}"
    )
    tm = ledger.get("trade_match") or {}
    if tm:
        print(
            f"  match: matched={tm.get('matched_n')} "
            f"ex_only={tm.get('exchange_only_n')} "
            f"local_only={tm.get('local_only_n')} "
            f"pnl_gap={tm.get('pnl_gap_sum')}"
        )
    print(f"wrote {STATE_DIR / 'wallet_day_ledger.json'}")


def main() -> int:
    _load_env()
    ap = argparse.ArgumentParser(description="Wallet-aligned daily ledger")
    ap.add_argument("--day", default="", help="YYYY-MM-DD (Asia/Shanghai); default=today")
    ap.add_argument("--no-exchange", action="store_true", help="Skip Binance income fetch")
    ap.add_argument("--with-fills", action="store_true", default=True, help="Also pull userTrades for match")
    ap.add_argument("--no-fills", action="store_true", help="Skip userTrades pull")
    args = ap.parse_args()
    day = str(args.day or "").strip() or None
    with_fills = bool(args.with_fills) and (not bool(args.no_fills))
    t0 = time.time()
    ledger = asyncio.run(_run(day=day, no_exchange=bool(args.no_exchange), with_fills=with_fills))
    _print_summary(ledger)
    print(f"elapsed={time.time() - t0:.1f}s")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
