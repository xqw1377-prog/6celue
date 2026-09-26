#!/usr/bin/env python3
"""Combined portfolio backtest under live constraints (7/4/SAB/funding/slippage)."""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine.coin_registry import default_symbols_usdt
from engine.strategy_chain import run_strategy_chain


def main() -> None:
    ap = argparse.ArgumentParser(description="Portfolio-constrained strategy_chain replay")
    ap.add_argument("--hours", type=float, default=24 * 30)
    ap.add_argument("--allow-tiers", default="SAB")
    ap.add_argument("--max-total", type=int, default=7)
    ap.add_argument("--max-same", type=int, default=4)
    ap.add_argument("--out", default="")
    args = ap.parse_args()

    os.environ.setdefault("V5_STRATEGY_PARITY_MODE", "1")
    os.environ["OPEN_ALLOW_TIERS"] = str(args.allow_tiers)
    os.environ["V5_MAX_CONCURRENT_POSITIONS"] = str(int(args.max_total))
    os.environ["V5_MAX_SAME_DIRECTION"] = str(int(args.max_same))
    os.environ.setdefault("V5_BACKTEST_FUNDING_ENABLE", "1")
    os.environ.setdefault("V5_BACKTEST_FUNDING_RATE_8H", "0.0001")
    os.environ.setdefault("V5_GRM_WALLET_SCALE_ENABLE", "1")

    end = datetime.now(timezone.utc)
    start = end - timedelta(hours=float(args.hours))
    ws = start.strftime("%Y-%m-%dT%H:%M:%S+00:00")
    we = end.strftime("%Y-%m-%dT%H:%M:%S+00:00")
    symbols = default_symbols_usdt(only_with_config=True)

    rep = run_strategy_chain(
        symbols=symbols,
        window_start_utc=ws,
        window_end_utc=we,
        allow_tiers=str(args.allow_tiers),
        enable_portfolio_gates=True,
    )
    summary = rep.get("summary") or {}
    meta = rep.get("meta") or {}
    mtm = rep.get("portfolio_mtm") or {}
    out = {
        "constraints": {
            "max_total": int(args.max_total),
            "max_same_direction": int(args.max_same),
            "allow_tiers": str(args.allow_tiers),
            "funding_enabled": os.environ.get("V5_BACKTEST_FUNDING_ENABLE"),
            "slippage_model": "per_coin_golden_cost_model",
        },
        "summary": {
            "executed_opens": int(summary.get("executed_opens", 0) or 0),
            "rejected_opens": int(summary.get("rejected_opens", 0) or 0),
            "close_events": int(summary.get("close_events", 0) or 0),
            "max_positions_open": int(mtm.get("max_positions_open", 0) or 0),
            "realized_pnl_usd_total": float(
                mtm.get("realized_pnl_usd_total", summary.get("realized_pnl_usd_total", 0.0)) or 0.0
            ),
            "total_pnl_usd": float(mtm.get("total_pnl_usd", 0.0) or 0.0),
            "total_return_pct": float(mtm.get("total_return_pct", 0.0) or 0.0),
            "max_dd_pct": float(mtm.get("max_dd_pct", 0.0) or 0.0),
            "portfolio_gate_rejects": meta.get("portfolio_gate_rejects", {}),
            "top_reject_reasons": summary.get("top_reject_reasons", []),
        },
        "window": {"start": ws, "end": we, "hours": float(args.hours)},
        "symbols": symbols,
    }
    text = json.dumps(out, ensure_ascii=False, indent=2)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    print(text)


if __name__ == "__main__":
    main()
