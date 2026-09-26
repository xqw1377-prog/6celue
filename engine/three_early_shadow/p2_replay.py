"""Load the independent P2 market dataset and run causal checkpoints."""
from __future__ import annotations

import gzip
import hashlib
import json
from pathlib import Path
from typing import Any

from engine.three_early_shadow.pressure import PressureSnapshot, TimedBar, replay_checkpoints

ROOT = Path(__file__).resolve().parents[2]
FIXTURE_DIR = ROOT / "tests" / "fixtures" / "three_early"
MARKET_DATASET = FIXTURE_DIR / "incident_20260910_2054_market.jsonl.gz"
MARKET_MANIFEST = FIXTURE_DIR / "incident_20260910_2054_market_manifest.json"


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def load_manifest(path: Path | None = None) -> dict[str, Any]:
    target = Path(path) if path is not None else MARKET_MANIFEST
    return json.loads(target.read_text(encoding="utf-8"))


def load_market_dataset(
    path: Path | None = None,
    *,
    manifest_path: Path | None = None,
) -> tuple[TimedBar, ...]:
    target = Path(path) if path is not None else MARKET_DATASET
    manifest = load_manifest(manifest_path)
    actual = sha256_file(target)
    expected = str(manifest.get("dataset_sha256") or "")
    if not expected or actual != expected:
        raise ValueError(f"P2 market fixture hash mismatch: expected={expected} actual={actual}")
    rows: list[TimedBar] = []
    with gzip.open(target, "rt", encoding="utf-8") as stream:
        for line in stream:
            if line.strip():
                rows.append(TimedBar.from_dict(json.loads(line)))
    if len(rows) != int(manifest.get("row_count") or -1):
        raise ValueError("P2 market fixture row count mismatch")
    return tuple(rows)


def replay_market_checkpoints(
    checkpoints_ms: list[int] | tuple[int, ...],
    *,
    path: Path | None = None,
    manifest_path: Path | None = None,
) -> tuple[PressureSnapshot, ...]:
    manifest = load_manifest(manifest_path)
    bars = load_market_dataset(path, manifest_path=manifest_path)
    assumption = int(manifest.get("assumed_arrival_delay_ms") or 0)
    return replay_checkpoints(
        bars,
        checkpoints_ms,
        arrival_assumption_ms=assumption,
    )
