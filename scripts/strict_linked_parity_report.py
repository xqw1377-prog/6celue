#!/usr/bin/env python3
"""Strict linked parity: lifecycle id uniqueness and linkage."""

from __future__ import annotations

import argparse
import json
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path


def _parse_utc(s: str) -> float:
    s = str(s or "").strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    return datetime.fromisoformat(s).timestamp()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--state", required=True)
    ap.add_argument("--window-start-utc", required=True)
    ap.add_argument("--window-end-utc", required=True)
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    data = json.loads(Path(args.state).read_text(encoding="utf-8"))
    trades = [t for t in (data.get("trades") or []) if not t.get("invalid_for_parity")]
    lc_ids = [str(t.get("position_lifecycle_id") or "") for t in trades if t.get("position_lifecycle_id")]
    dup = sum(1 for _, c in Counter(lc_ids).items() if c > 1)
    strict_linked = sum(
        1 for t in trades
        if t.get("position_lifecycle_id") and t.get("client_order_id") and t.get("open_client_order_id")
    )
    n = len(trades) or 1
    out = {
        "summary": {
            "strict_linked_trades": strict_linked,
            "valid_trades": len(trades),
            "strict_linked_rate_pct": round(strict_linked / n * 100.0, 4),
            "duplicate_lifecycle_rows": int(dup),
        }
    }
    Path(args.out).write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
