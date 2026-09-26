#!/usr/bin/env python3
"""Capture replay feed snapshot (bars) for parity window."""

from __future__ import annotations

import argparse
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path


def _parse_utc(s: str) -> float:
    s = str(s or "").strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    return datetime.fromisoformat(s).timestamp()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--window-start-utc", required=True)
    ap.add_argument("--window-end-utc", required=True)
    ap.add_argument("--out-dir", required=True)
    args = ap.parse_args()

    out_dir = Path(args.out_dir)
    bars_out = out_dir / "bars"
    bars_out.mkdir(parents=True, exist_ok=True)
    repo = Path(__file__).resolve().parents[1]
    src = repo / "data" / "klines_3m"
    copied = 0
    if src.is_dir():
        for p in src.glob("*USDT*.json"):
            dst = bars_out / p.name
            try:
                shutil.copy2(p, dst)
                copied += 1
            except OSError:
                pass
    meta = {
        "window_start_utc": args.window_start_utc,
        "window_end_utc": args.window_end_utc,
        "bars_copied": copied,
        "source": str(src),
    }
    (out_dir / "manifest.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(meta, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
