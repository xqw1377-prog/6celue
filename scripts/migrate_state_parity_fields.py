#!/usr/bin/env python3
"""Migrate state.json with parity window metadata for strict linked reports."""

from __future__ import annotations

import argparse
import json
from datetime import datetime, timezone
from pathlib import Path


def _parse_utc(s: str) -> float:
    s = str(s or "").strip()
    if not s:
        return 0.0
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    return datetime.fromisoformat(s).timestamp()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--state", required=True)
    ap.add_argument("--window-start-utc", required=True)
    ap.add_argument("--window-end-utc", required=True)
    ap.add_argument("--match-lookback-seconds", type=float, default=259200)
    ap.add_argument("--apply", action="store_true")
    args = ap.parse_args()

    p = Path(args.state)
    data = json.loads(p.read_text(encoding="utf-8"))
    ws = _parse_utc(args.window_start_utc)
    we = _parse_utc(args.window_end_utc)
    parity = data.setdefault("parity", {})
    parity["window_start_ts"] = ws
    parity["window_end_ts"] = we
    parity["match_lookback_seconds"] = float(args.match_lookback_seconds)
    parity["migrated_at"] = datetime.now(timezone.utc).isoformat()
    if args.apply:
        p.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
    print(json.dumps({"ok": True, "state": str(p), "parity": parity}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
