#!/usr/bin/env python3
"""Compare live window vs offline strategy_chain replay."""

from __future__ import annotations

import argparse
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from engine.coin_registry import default_symbols_usdt
from engine.strategy_chain import run_strategy_chain


def _parse_utc(s: str) -> float:
    s = str(s or "").strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    return datetime.fromisoformat(s).timestamp()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--window-start-utc", required=True)
    ap.add_argument("--window-end-utc", required=True)
    ap.add_argument("--offline-mode", default="strategy_chain")
    ap.add_argument("--strict-comparable-only", action="store_true")
    ap.add_argument("--replay-feed", default="")
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    if args.replay_feed:
        os.environ["REPLAY_FEED_PATH"] = str(args.replay_feed)

    symbols = default_symbols_usdt(only_with_config=True)
    rep = run_strategy_chain(
        symbols=symbols,
        window_start_utc=args.window_start_utc,
        window_end_utc=args.window_end_utc,
        allow_tiers=os.environ.get("OPEN_ALLOW_TIERS", "SAB"),
        enable_portfolio_gates=True,
        replay_feed_dir=str(args.replay_feed or os.environ.get("REPLAY_FEED_PATH", "")),
    )
    summary = rep.get("summary") or {}
    out = {
        "summary": {
            "offline_mode": args.offline_mode,
            "executed_opens": int(summary.get("executed_opens", 0) or 0),
            "rejected_opens": int(summary.get("rejected_opens", 0) or 0),
            "max_positions_open": int(summary.get("max_positions_open", 0) or 0),
            "portfolio_gate_rejects": (rep.get("meta") or {}).get("portfolio_gate_rejects", {}),
            "realized_pnl_usd_total": float(
                (rep.get("portfolio_mtm") or {}).get("realized_pnl_usd_total", 0.0) or 0.0
            ),
        },
        "report": rep,
    }
    Path(args.out).write_text(json.dumps(out, ensure_ascii=False), encoding="utf-8")
    print(json.dumps(out["summary"], ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
