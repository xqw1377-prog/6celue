"""Build the independent P2 market fixture from the BTC 3m archive.

Historical archive rows do not contain observed network arrival timestamps.
This builder therefore records an explicit close_time + 1000ms assumption.
The generated dataset is diagnostic-only and must never be called exact.
"""
from __future__ import annotations

import gzip
import hashlib
import json
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd

ROOT = Path(__file__).resolve().parents[2]
SOURCE = ROOT / "data" / "btc_futures_3m_4y.parquet"
OUT_DIR = ROOT / "tests" / "fixtures" / "three_early"
DATASET = OUT_DIR / "incident_20260910_2054_market.jsonl.gz"
MANIFEST = OUT_DIR / "incident_20260910_2054_market_manifest.json"
INCIDENT = OUT_DIR / "incident_20260910_2054.json"

START_MS = int(datetime(2026, 6, 1, tzinfo=timezone.utc).timestamp() * 1000)
END_MS = int(datetime(2026, 9, 11, tzinfo=timezone.utc).timestamp() * 1000)
ASSUMED_DELAY_MS = 1000


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def main() -> None:
    frame = pd.read_parquet(
        SOURCE,
        columns=["timestamp", "open", "high", "low", "close", "volume", "close_time"],
    )
    frame = frame[(frame["timestamp"] >= START_MS) & (frame["timestamp"] < END_MS)].copy()
    frame.sort_values("timestamp", inplace=True)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    with gzip.open(DATASET, "wt", encoding="utf-8", newline="\n", compresslevel=9) as stream:
        for row in frame.itertuples(index=False):
            record = {
                "open_time_ms": int(row.timestamp),
                "close_time_ms": int(row.close_time),
                "arrival_time_ms": int(row.close_time) + ASSUMED_DELAY_MS,
                "open": float(row.open),
                "high": float(row.high),
                "low": float(row.low),
                "close": float(row.close),
                "volume": float(row.volume),
                "arrival_mode": "DELAY_ASSUMPTION_REPLAY",
                "source": "BINANCE_UM_BTCUSDT_3M_ARCHIVE",
            }
            stream.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")
    manifest = {
        "dataset_id": "P2_BTCUSDT_3M_20260601_20260911",
        "linked_incident_id": "20260910T2051_2054_FAST_PROBE_SHORT",
        "source_path": "data/btc_futures_3m_4y.parquet",
        "source_has_observed_arrival_time": False,
        "replay_mode": "DELAY_ASSUMPTION_REPLAY",
        "arrival_assumption": "arrival_time_ms = close_time_ms + 1000",
        "assumed_arrival_delay_ms": ASSUMED_DELAY_MS,
        "coverage_start_ms": int(frame["timestamp"].min()),
        "coverage_end_ms": int(frame["close_time"].max()),
        "row_count": int(len(frame)),
        "dataset_sha256": sha256_file(DATASET),
        "incident_fixture_path": "tests/fixtures/three_early/incident_20260910_2054.json",
        "incident_fixture_sha256": sha256_file(INCIDENT),
        "pressure_version": "diagnostic-pressure-v1-unregistered",
        "formal_thresholds_registered": False,
        "permissions_evaluated": False,
        "three_early_capability": "NOT_YET_EVALUATED",
        "chase_block_2054": "NOT_YET_EVALUATED",
        "paper": "HOLD",
        "live": "DENIED",
    }
    MANIFEST.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(manifest, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
