"""Build the frozen P3 cross-market diagnostic dataset.

No source archive has historical network arrival timestamps, so every row is
explicitly marked close_time + 1000ms (DELAY_ASSUMPTION_REPLAY).
"""
from __future__ import annotations

import gzip
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

from engine.coin_registry import DEFAULT_SYMBOLS_ORDER, symbol_to_coin

ROOT = Path(__file__).resolve().parents[2]
OUT_DIR = ROOT / "tests" / "fixtures" / "three_early"
DATASET = OUT_DIR / "p3_cross_market_20260907_11.jsonl.gz"
MANIFEST = OUT_DIR / "p3_cross_market_20260907_11_manifest.json"
PREREG = OUT_DIR / "p3_diagnostic_preregistration.json"
INCIDENT = OUT_DIR / "incident_20260910_2054.json"

START_MS = int(datetime(2026, 9, 7, tzinfo=timezone.utc).timestamp() * 1000)
END_MS = int(datetime(2026, 9, 11, tzinfo=timezone.utc).timestamp() * 1000)
ASSUMED_DELAY_MS = 1000


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main() -> None:
    rows: list[dict] = []
    coverage: dict[str, dict] = {}
    for symbol in DEFAULT_SYMBOLS_ORDER:
        coin = symbol_to_coin(symbol).lower()
        source = ROOT / "data" / f"{coin}_futures_3m_4y.parquet"
        frame = pd.read_parquet(
            source,
            columns=["timestamp", "open", "high", "low", "close", "volume", "close_time"],
        )
        frame = frame[(frame["timestamp"] >= START_MS) & (frame["timestamp"] < END_MS)].copy()
        frame.sort_values("timestamp", inplace=True)
        coverage[symbol] = {
            "source_path": source.relative_to(ROOT).as_posix(),
            "rows": int(len(frame)),
            "start_ms": int(frame["timestamp"].min()) if len(frame) else 0,
            "end_ms": int(frame["close_time"].max()) if len(frame) else 0,
        }
        for row in frame.itertuples(index=False):
            rows.append({
                "symbol": symbol,
                "open_time_ms": int(row.timestamp),
                "close_time_ms": int(row.close_time),
                "arrival_time_ms": int(row.close_time) + ASSUMED_DELAY_MS,
                "open": float(row.open),
                "high": float(row.high),
                "low": float(row.low),
                "close": float(row.close),
                "volume": float(row.volume),
                "arrival_mode": "DELAY_ASSUMPTION_REPLAY",
            })
    rows.sort(key=lambda x: (x["arrival_time_ms"], x["symbol"]))
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    with gzip.open(DATASET, "wt", encoding="utf-8", newline="\n", compresslevel=9) as stream:
        for row in rows:
            stream.write(json.dumps(row, ensure_ascii=False, separators=(",", ":")) + "\n")
    manifest = {
        "dataset_id": "P3_CROSS_MARKET_24_20260907_11",
        "symbols": list(DEFAULT_SYMBOLS_ORDER),
        "symbol_count": len(DEFAULT_SYMBOLS_ORDER),
        "coverage": coverage,
        "row_count": len(rows),
        "replay_mode": "DELAY_ASSUMPTION_REPLAY",
        "source_has_observed_arrival_time": False,
        "arrival_assumption": "arrival_time_ms = close_time_ms + 1000",
        "assumed_arrival_delay_ms": ASSUMED_DELAY_MS,
        "dataset_sha256": sha256_file(DATASET),
        "preregistration_sha256": sha256_file(PREREG),
        "incident_fixture_sha256": sha256_file(INCIDENT),
        "formal_oos_evaluation": "HOLD",
        "paper": "HOLD",
        "live": "DENIED",
    }
    MANIFEST.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps({k: v for k, v in manifest.items() if k != "coverage"}, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
