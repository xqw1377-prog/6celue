#!/usr/bin/env python3
"""Check replay feed bar file presence (input hash proxy)."""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

from engine.coin_registry import default_symbols_usdt


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--replay-feed", required=True)
    ap.add_argument("--window-start-utc", required=True)
    ap.add_argument("--window-end-utc", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    bars_dir = Path(args.replay_feed) / "bars"
    symbols = default_symbols_usdt(only_with_config=True)
    checked = 0
    matched = 0
    for sym in symbols:
        coin = sym.replace("USDT", "").lower()
        checked += 1
        candidates = list(bars_dir.glob(f"*{coin}*")) if bars_dir.is_dir() else []
        if candidates:
            matched += 1
    rate = (matched / checked * 100.0) if checked else 0.0
    out = {
        "summary": {
            "input_hash_match_rate_pct": round(rate, 4),
            "checked_coins": checked,
            "matched_coins": matched,
            "skipped": False,
        }
    }
    Path(args.out).write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
