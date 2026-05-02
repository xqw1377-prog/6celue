#!/usr/bin/env python3
"""Check input hash match rate between replay snapshot and run_v5 loaded data."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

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


def _hash_rows(rows: list[tuple[int, float, float, float, float, float]]) -> str:
    h = hashlib.sha256()
    for r in rows:
        line = f"{r[0]}|{r[1]:.12f}|{r[2]:.12f}|{r[3]:.12f}|{r[4]:.12f}|{r[5]:.12f}\n"
        h.update(line.encode("utf-8"))
    return h.hexdigest()


def _rows_from_jsonl(path: Path, symbol: str, start_ms: int, end_ms: int) -> list[tuple[int, float, float, float, float, float]]:
    by_ts: dict[int, tuple[int, float, float, float, float, float]] = {}
    with open(path, "r", encoding="utf-8") as f:
        for ln in f:
            s = ln.strip()
            if not s:
                continue
            try:
                o = json.loads(s)
            except Exception:
                continue
            sym = str(o.get("symbol") or "").upper().strip()
            if sym and sym != symbol:
                continue
            ts = int(float(o.get("timestamp")))
            if not (start_ms <= ts < end_ms):
                continue
            by_ts[int(ts)] = (
                ts,
                float(o.get("open")),
                float(o.get("high")),
                float(o.get("low")),
                float(o.get("close")),
                float(o.get("volume")),
            )
    out = list(by_ts.values())
    out.sort(key=lambda x: x[0])
    return out


def _rows_from_runv5(coin: str, replay_feed: str, start_ms: int, end_ms: int) -> list[tuple[int, float, float, float, float, float]]:
    prev_start = os.environ.get("BACKTEST_START_TS_MS")
    prev_end = os.environ.get("BACKTEST_END_TS_MS")
    prev_feed = os.environ.get("REPLAY_FEED_PATH")
    try:
        os.environ["BACKTEST_START_TS_MS"] = str(int(start_ms))
        os.environ["BACKTEST_END_TS_MS"] = str(int(end_ms))
        os.environ["REPLAY_FEED_PATH"] = str(replay_feed)
        df = run_v5.load_data(coin).sort("timestamp")
        rows = []
        for r in df.to_dicts():
            rows.append(
                (
                    int(r["timestamp"]),
                    float(r["open"]),
                    float(r["high"]),
                    float(r["low"]),
                    float(r["close"]),
                    float(r["volume"]),
                )
            )
        return rows
    finally:
        if prev_start is None:
            os.environ.pop("BACKTEST_START_TS_MS", None)
        else:
            os.environ["BACKTEST_START_TS_MS"] = prev_start
        if prev_end is None:
            os.environ.pop("BACKTEST_END_TS_MS", None)
        else:
            os.environ["BACKTEST_END_TS_MS"] = prev_end
        if prev_feed is None:
            os.environ.pop("REPLAY_FEED_PATH", None)
        else:
            os.environ["REPLAY_FEED_PATH"] = prev_feed


def main() -> None:
    p = argparse.ArgumentParser(description="Check input hash match rate")
    p.add_argument("--replay-feed", required=True, help="Replay feed directory")
    p.add_argument("--window-start-utc", required=True)
    p.add_argument("--window-end-utc", required=True)
    p.add_argument("--coins", type=str, default="", help="Comma-separated coins (default: from manifest)")
    p.add_argument("--out", type=str, default="")
    args = p.parse_args()

    feed_dir = Path(str(args.replay_feed).strip())
    bars_dir = feed_dir / "bars"
    if not bars_dir.exists():
        bars_dir = feed_dir
        if not bars_dir.exists():
            raise SystemExit(f"replay feed dir not found: {feed_dir}")

    start_ms = _parse_iso_utc(args.window_start_utc)
    end_ms = _parse_iso_utc(args.window_end_utc)

    if str(args.coins).strip():
        coins = sorted({c.strip().upper() for c in str(args.coins).split(",") if c.strip()})
    else:
        coins = []
        for f in bars_dir.glob("*.jsonl"):
            nm = f.stem.upper()
            if nm.endswith("USDT"):
                coins.append(nm[:-4])
        coins = sorted(set(coins))

    rows: list[dict[str, Any]] = []
    matched = 0
    checked = 0
    for coin in coins:
        if coin not in run_v5.COIN_MAP:
            continue
        symbol = f"{coin}USDT"
        fpath = bars_dir / f"{symbol}.jsonl"
        if not fpath.exists():
            continue
        snap_rows = _rows_from_jsonl(fpath, symbol, start_ms, end_ms)
        rv_rows = _rows_from_runv5(coin, str(feed_dir), start_ms, end_ms)
        snap_hash = _hash_rows(snap_rows)
        rv_hash = _hash_rows(rv_rows)
        ok = snap_hash == rv_hash and len(snap_rows) == len(rv_rows)
        checked += 1
        matched += int(ok)
        rows.append(
            {
                "coin": coin,
                "symbol": symbol,
                "snapshot_rows": len(snap_rows),
                "runv5_rows": len(rv_rows),
                "snapshot_hash": snap_hash,
                "runv5_hash": rv_hash,
                "match": ok,
            }
        )

    rate = round((matched / checked * 100.0) if checked > 0 else 0.0, 2)
    report = {
        "generated_at_utc": datetime.now(tz=timezone.utc).isoformat(),
        "window_start_utc": datetime.fromtimestamp(start_ms / 1000.0, tz=timezone.utc).isoformat(),
        "window_end_utc": datetime.fromtimestamp(end_ms / 1000.0, tz=timezone.utc).isoformat(),
        "checked_symbols": checked,
        "matched_symbols": matched,
        "input_hash_match_rate_pct": rate,
        "rows": rows,
    }
    print(json.dumps(report, ensure_ascii=False, indent=2))
    if str(args.out).strip():
        out = Path(str(args.out).strip())
        if not out.is_absolute():
            out = ROOT / out
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        print(f"[Wrote] {out}")


if __name__ == "__main__":
    main()
