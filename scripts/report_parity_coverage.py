#!/usr/bin/env python3
"""Parity coverage report from state trades / agents."""

from __future__ import annotations

import argparse
import json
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

    ws = _parse_utc(args.window_start_utc)
    we = _parse_utc(args.window_end_utc)
    data = json.loads(Path(args.state).read_text(encoding="utf-8"))
    trades = list(data.get("trades") or [])
    total = len(trades)
    linked = 0
    invalid = 0
    for t in trades:
        if bool(t.get("invalid_for_parity")):
            invalid += 1
        if t.get("position_lifecycle_id") and t.get("client_order_id"):
            linked += 1
    valid = max(0, total - invalid)
    linked_rate = (linked / valid * 100.0) if valid else 100.0
    invalid_rate = (invalid / total * 100.0) if total else 0.0
    out = {
        "summary": {
            "total_trades": total,
            "valid_trades": valid,
            "linked_trades": linked,
            "invalid_trades": invalid,
            "linked_rate_pct": round(linked_rate, 4),
            "invalid_rate_pct": round(invalid_rate, 4),
            "window_start_ts": ws,
            "window_end_ts": we,
        }
    }
    Path(args.out).write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(out, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
