"""P3.8A macro split labels for post-repair V4 prep (P3.7 val fold frozen)."""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

SPLIT_LABELS = (
    "DEV_TRAIN",
    "DEV_VALIDATION_NEW",
    "PURGED",
    "EMBARGOED",
    "DEV_VALIDATION_LEGACY_P37",
)

ROOT = Path(__file__).resolve().parents[2]


def load_p37_frozen_validation_ids(p37_result_path: Path | None = None) -> frozenset[str]:
    """Macro ids that consumed P3.7 DEV_VAL fold — frozen as dev evidence only."""
    path = p37_result_path or ROOT / "analysis" / "three_early_p37_20260911" / "p37_strength_persistence_result.json"
    if not path.exists():
        return frozenset()
    data = json.loads(path.read_text(encoding="utf-8"))
    ids: set[str] = set()
    for row in data.get("feature_coverage_table") or data.get("per_macro_metrics") or []:
        if row.get("split") == "DEV_VAL":
            ids.add(str(row["macro_regime_id"]))
    return frozenset(ids)


def assign_p38a_split(
    macro_id: str,
    start_ms: int,
    *,
    purge_ms: int,
    embargo_ms: int,
    p37_frozen_ids: frozenset[str] | None = None,
) -> str:
    frozen = p37_frozen_ids if p37_frozen_ids is not None else load_p37_frozen_validation_ids()
    if macro_id in frozen:
        return "DEV_VALIDATION_LEGACY_P37"
    if start_ms >= embargo_ms:
        return "EMBARGOED"
    if start_ms >= purge_ms:
        return "PURGED"
    if hash(macro_id) % 5 == 0:
        return "DEV_VALIDATION_NEW"
    return "DEV_TRAIN"


def annotate_macros(
    macros: list[dict[str, Any]],
    *,
    purge_ms: int,
    embargo_ms: int,
    p37_frozen_ids: frozenset[str] | None = None,
) -> list[dict[str, Any]]:
    frozen = p37_frozen_ids if p37_frozen_ids is not None else load_p37_frozen_validation_ids()
    out = []
    for m in macros:
        mid = str(m["macro_regime_id"])
        start_ms = int(m.get("start_ms") or m.get("macro_start_ms") or 0)
        split = assign_p38a_split(
            mid, start_ms, purge_ms=purge_ms, embargo_ms=embargo_ms, p37_frozen_ids=frozen,
        )
        row = dict(m)
        row["p38a_split"] = split
        row["v4_selection_allowed"] = split == "DEV_VALIDATION_NEW"
        row["p37_validation_frozen"] = split == "DEV_VALIDATION_LEGACY_P37"
        out.append(row)
    return out
