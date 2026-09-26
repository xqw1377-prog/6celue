"""P3.9 time-forward grouped split on the frozen 52 macros."""
from __future__ import annotations

from typing import Any

SPLIT_TRAIN = "DEV_TRAIN_P39"
SPLIT_VAL = "DEV_VAL_P39"
SPLIT_PURGED = "PURGED_P39"


def assign_time_forward(
    rows: list[dict[str, Any]],
    *,
    train_fraction: float = 0.70,
    purge_ms: int = 14_400_000,
) -> list[dict[str, Any]]:
    ordered = sorted(rows, key=lambda r: (int(r["start_ms"]), str(r["macro_regime_id"])))
    if not ordered:
        return []
    cut_i = max(1, min(len(ordered) - 1, int(round(len(ordered) * train_fraction))))
    cut_end_ms = int(ordered[cut_i - 1]["end_ms"])
    embargo_ms = cut_end_ms + int(purge_ms)
    out: list[dict[str, Any]] = []
    for row in ordered:
        item = dict(row)
        end_ms = int(row["end_ms"])
        start_ms = int(row["start_ms"])
        if end_ms <= cut_end_ms:
            item["p39_split"] = SPLIT_TRAIN
        elif start_ms >= embargo_ms:
            item["p39_split"] = SPLIT_VAL
        else:
            item["p39_split"] = SPLIT_PURGED
        item["p39_cut_end_ms"] = cut_end_ms
        item["p39_embargo_ms"] = embargo_ms
        out.append(item)
    return out


def chronological_tercile(start_ms: int, all_starts: list[int]) -> int:
    ordered = sorted(all_starts)
    n = len(ordered)
    if n == 0:
        return 1
    i = next((k for k, t in enumerate(ordered) if t == start_ms), 0)
    if i < n / 3:
        return 1
    if i < 2 * n / 3:
        return 2
    return 3
