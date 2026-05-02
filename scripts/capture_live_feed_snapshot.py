#!/usr/bin/env python3
"""Capture replay feed snapshots into jsonl bars format."""

from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path

import polars as pl

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import run_v5


def _parse_iso_utc(s: str) -> int:
    raw = str(s).strip()
    if raw.endswith("Z"):
        raw = raw[:-1] + "+00:00"
    dt = datetime.fromisoformat(raw)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return int(dt.timestamp() * 1000)


def _coin_to_symbol(coin: str) -> str:
    return f"{str(coin).upper()}USDT"


def _bars_for_coin(coin: str, start_ms: int, end_ms: int) -> list[dict]:
    if coin not in run_v5.COIN_MAP:
        return []
    pq = ROOT / "data" / run_v5.COIN_MAP[coin][1]
    if not pq.exists():
        return []
    df = pl.read_parquet(pq).filter((pl.col("timestamp") >= int(start_ms)) & (pl.col("timestamp") < int(end_ms)))
    if len(df) == 0:
        return []
    symbol = _coin_to_symbol(coin)
    out: list[dict] = []
    for r in df.sort("timestamp").to_dicts():
        out.append(
            {
                "event_type": "bar",
                "symbol": symbol,
                "timestamp": int(r["timestamp"]),
                "open": float(r["open"]),
                "high": float(r["high"]),
                "low": float(r["low"]),
                "close": float(r["close"]),
                "volume": float(r["volume"]),
                "source": "parquet_snapshot",
            }
        )
    return out


def _write_jsonl(path: Path, rows: list[dict]) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    h = hashlib.sha256()
    with open(path, "w", encoding="utf-8") as f:
        for row in rows:
            line = json.dumps(row, ensure_ascii=False)
            f.write(line + "\n")
            h.update((line + "\n").encode("utf-8"))
    return h.hexdigest()


def main() -> None:
    p = argparse.ArgumentParser(description="Capture replay feed snapshot (jsonl bars)")
    p.add_argument("--coins", type=str, default="", help="Comma-separated coins; default: all in run_v5.COIN_MAP")
    p.add_argument("--window-start-utc", type=str, required=True)
    p.add_argument("--window-end-utc", type=str, required=True)
    p.add_argument("--out-dir", type=str, default="", help="Default: outputs/live_feed_snapshots/<stamp>")
    args = p.parse_args()

    start_ms = _parse_iso_utc(args.window_start_utc)
    end_ms = _parse_iso_utc(args.window_end_utc)
    if end_ms <= start_ms:
        raise SystemExit("window-end must be later than window-start")

    if str(args.coins or "").strip():
        coins = sorted({c.strip().upper() for c in str(args.coins).split(",") if c.strip()})
    else:
        coins = sorted(run_v5.COIN_MAP.keys())

    stamp = datetime.now(tz=timezone.utc).strftime("%Y%m%d_%H%M%S")
    out_dir = Path(str(args.out_dir).strip() or f"outputs/live_feed_snapshots/{stamp}")
    bars_dir = out_dir / "bars"
    manifest = {
        "generated_at_utc": datetime.now(tz=timezone.utc).isoformat(),
        "window_start_utc": datetime.fromtimestamp(start_ms / 1000.0, tz=timezone.utc).isoformat(),
        "window_end_utc": datetime.fromtimestamp(end_ms / 1000.0, tz=timezone.utc).isoformat(),
        "coins": [],
    }

    total = 0
    for coin in coins:
        rows = _bars_for_coin(coin, start_ms, end_ms)
        if not rows:
            continue
        symbol = _coin_to_symbol(coin)
        fp = bars_dir / f"{symbol}.jsonl"
        digest = _write_jsonl(fp, rows)
        total += len(rows)
        manifest["coins"].append(
            {
                "coin": coin,
                "symbol": symbol,
                "rows": len(rows),
                "file": str(fp.relative_to(out_dir)).replace("\\", "/"),
                "sha256": digest,
            }
        )

    out_dir.mkdir(parents=True, exist_ok=True)
    (out_dir / "manifest.json").write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote snapshot: {out_dir}")
    print(f"coins={len(manifest['coins'])} rows={total}")


if __name__ == "__main__":
    main()