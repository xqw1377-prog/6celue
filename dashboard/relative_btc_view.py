"""Pure view helpers for the relative-BTC card values."""
from __future__ import annotations

import time
from typing import Any


def fresh_rows_by_symbol(
    matrix_doc: dict[str, Any] | None,
    *,
    now_ms: int | None = None,
    max_age_ms: int = 180_000,
) -> dict[str, dict[str, Any]]:
    doc = matrix_doc if isinstance(matrix_doc, dict) else {}
    now = int(now_ms or time.time() * 1000)
    minute_ms = int(doc.get("minute_ms", 0) or 0)
    age = now - minute_ms
    if minute_ms <= 0 or age < 0 or age > max(1, int(max_age_ms)):
        return {}
    return {
        str(row.get("symbol") or "").upper(): row
        for row in (doc.get("rows") or [])
        if (
            isinstance(row, dict)
            and str(row.get("symbol") or "").strip()
            and str((row.get("quality") or {}).get("status") or "").upper()
            != "MISSING"
        )
    }

