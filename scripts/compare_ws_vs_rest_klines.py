from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
import time
from collections import defaultdict
from datetime import datetime
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dotenv import find_dotenv, load_dotenv

from exchange.binance_client import BinanceClient
from exchange.binance_ws import MultiStreamManager


def _now_tag() -> str:
    return datetime.now().strftime("%Y%m%d_%H%M%S")


def _float(v: Any) -> float:
    try:
        return float(v)
    except Exception:
        return 0.0


def _diff(a: float, b: float) -> float:
    return abs(float(a) - float(b))


async def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument(
        "--symbols",
        nargs="*",
        default=["SUIUSDT", "LINKUSDT", "FETUSDT", "ETHUSDT", "XMRUSDT"],
    )
    ap.add_argument("--testnet", action="store_true")
    ap.add_argument("--target-bars", type=int, default=2)
    ap.add_argument("--timeout-sec", type=int, default=900)
    ap.add_argument("--interval", type=str, default="3m")
    ap.add_argument("--eps", type=float, default=1e-9)
    args = ap.parse_args()

    load_dotenv(find_dotenv())

    api_key = os.environ.get("BINANCE_API_KEY", "") or ""
    api_secret = os.environ.get("BINANCE_API_SECRET", "") or ""
    client = BinanceClient(api_key=api_key, api_secret=api_secret, testnet=bool(args.testnet))

    symbols = [str(s).upper().strip() for s in (args.symbols or []) if str(s).strip()]
    if not symbols:
        return 2

    collected: dict[str, list[dict[str, Any]]] = defaultdict(list)

    async def _on_kline(symbol: str, bar: dict[str, Any]) -> None:
        if not bar.get("is_closed"):
            return
        collected[symbol].append(dict(bar))

    msm = MultiStreamManager(symbols=symbols, interval=str(args.interval), testnet=bool(args.testnet))
    for s in symbols:
        msm.register_callback(s, _on_kline)

    ws_task = asyncio.create_task(msm.start())
    start = time.time()
    try:
        while True:
            if all(len(collected[s]) >= int(args.target_bars) for s in symbols):
                break
            if (time.time() - start) >= float(args.timeout_sec):
                break
            await asyncio.sleep(1.0)
    finally:
        try:
            await msm.stop()
        except Exception:
            pass
        try:
            ws_task.cancel()
        except Exception:
            pass

    out: dict[str, Any] = {
        "symbols": symbols,
        "interval": str(args.interval),
        "target_bars": int(args.target_bars),
        "timeout_sec": int(args.timeout_sec),
        "collected_counts": {s: len(collected[s]) for s in symbols},
        "rows": [],
    }

    interval_ms = 180_000 if str(args.interval) == "3m" else 0
    for sym in symbols:
        for bar in collected.get(sym, [])[: int(args.target_bars)]:
            ts_ms = int(bar.get("timestamp", 0) or 0)
            if not ts_ms:
                continue
            end_ms = ts_ms + max(0, interval_ms - 1)
            rest = await client.get_klines(sym, interval=str(args.interval), limit=2, startTime=ts_ms, endTime=end_ms)
            rest_bar = rest[0] if rest else {}
            row = {
                "symbol": sym,
                "ts_ms": ts_ms,
                "ws": {
                    "o": _float(bar.get("open")),
                    "h": _float(bar.get("high")),
                    "l": _float(bar.get("low")),
                    "c": _float(bar.get("close")),
                    "v": _float(bar.get("volume")),
                    "close_time": int(bar.get("close_time", 0) or 0),
                },
                "rest": {
                    "o": _float(rest_bar.get("open")),
                    "h": _float(rest_bar.get("high")),
                    "l": _float(rest_bar.get("low")),
                    "c": _float(rest_bar.get("close")),
                    "v": _float(rest_bar.get("volume")),
                    "close_time": int(rest_bar.get("close_time", 0) or 0),
                },
            }
            diffs = {
                "o": _diff(row["ws"]["o"], row["rest"]["o"]),
                "h": _diff(row["ws"]["h"], row["rest"]["h"]),
                "l": _diff(row["ws"]["l"], row["rest"]["l"]),
                "c": _diff(row["ws"]["c"], row["rest"]["c"]),
                "v": _diff(row["ws"]["v"], row["rest"]["v"]),
            }
            row["diffs"] = diffs
            row["ok"] = all(v <= float(args.eps) for v in diffs.values())
            out["rows"].append(row)

    out_path = ROOT / "docs" / "baselines" / f"ws_vs_rest_{_now_tag()}.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(out, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(str(out_path))
    bad = [r for r in out.get("rows", []) if not r.get("ok")]
    if bad:
        print(f"DIFF_FOUND {len(bad)}/{len(out.get('rows', []))}")
        return 1
    print(f"OK {len(out.get('rows', []))}")
    return 0


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))

