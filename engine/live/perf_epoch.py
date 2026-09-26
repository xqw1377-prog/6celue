"""Dashboard / KPI performance epoch. Does not change exchange history."""
from __future__ import annotations

import json
import time
from pathlib import Path
from typing import Any


EPOCH_NAME = "perf_epoch.json"


def epoch_path(state_dir: Path | str) -> Path:
    return Path(state_dir) / EPOCH_NAME


def load_perf_epoch(state_dir: Path | str) -> dict[str, Any] | None:
    p = epoch_path(state_dir)
    if not p.exists():
        return None
    try:
        d = json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None
    if not isinstance(d, dict):
        return None
    return d


def save_perf_epoch(
    state_dir: Path | str,
    *,
    initial_balance: float,
    since_ts: float | None = None,
    note: str = "",
) -> dict[str, Any]:
    d = {
        "since_ts": float(since_ts if since_ts is not None else time.time()),
        "initial_balance": float(initial_balance or 0.0),
        "note": str(note or ""),
        "written_at": time.time(),
    }
    p = epoch_path(state_dir)
    tmp = p.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(d, ensure_ascii=False, indent=2), encoding="utf-8")
    tmp.replace(p)
    return d


def epoch_since_ts(epoch: dict[str, Any] | None) -> float:
    if not epoch:
        return 0.0
    try:
        return float(epoch.get("since_ts") or 0.0)
    except (TypeError, ValueError):
        return 0.0


def epoch_initial_balance(epoch: dict[str, Any] | None) -> float:
    if not epoch:
        return 0.0
    try:
        return float(epoch.get("initial_balance") or 0.0)
    except (TypeError, ValueError):
        return 0.0


def trade_in_epoch(closed_at: float, epoch: dict[str, Any] | None) -> bool:
    since = epoch_since_ts(epoch)
    if since <= 0:
        return True
    try:
        return float(closed_at or 0.0) + 1e-9 >= since
    except (TypeError, ValueError):
        return False
