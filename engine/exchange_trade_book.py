"""Exchange-true close book. Wallet REALIZED_PNL is the row source.

trades.jsonl is not performance truth. This book is written from
/fapi/v1/income REALIZED_PNL (and optional execution-event class tags).
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

BOOK_NAME = "exchange_trade_book.jsonl"


def book_path(state_dir: Path | str) -> Path:
    return Path(state_dir) / BOOK_NAME


def _row_key(row: dict[str, Any]) -> str:
    return "|".join(
        [
            str(row.get("symbol") or "").upper(),
            str(row.get("trade_id") or row.get("info") or ""),
            str(row.get("tran_id") or ""),
            str(row.get("ts") or ""),
        ]
    )


def load_keys(path: Path) -> set[str]:
    keys: set[str] = set()
    if not path.exists():
        return keys
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line:
            continue
        try:
            obj = json.loads(line)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            keys.add(_row_key(obj))
    return keys


def upsert_realized_from_ledger(state_dir: Path | str, ledger: dict[str, Any]) -> int:
    """Append unseen REALIZED_PNL rows. Returns number added."""
    inc = ledger.get("exchange_income") if isinstance(ledger, dict) else None
    rows = (inc or {}).get("realized_rows") if isinstance(inc, dict) else None
    if not isinstance(rows, list) or not rows:
        return 0
    path = book_path(state_dir)
    path.parent.mkdir(parents=True, exist_ok=True)
    seen = load_keys(path)
    added = 0
    with path.open("a", encoding="utf-8") as f:
        for r in rows:
            if not isinstance(r, dict):
                continue
            rec = {
                "source": "exchange_income",
                "day": str(ledger.get("day") or ""),
                "ts": r.get("ts"),
                "symbol": str(r.get("symbol") or "").upper(),
                "income_type": "REALIZED_PNL",
                "realized": r.get("amount"),
                "trade_id": str(r.get("trade_id") or r.get("info") or ""),
                "tran_id": r.get("tran_id"),
            }
            key = _row_key(rec)
            if key in seen:
                continue
            f.write(json.dumps(rec, ensure_ascii=False) + "\n")
            seen.add(key)
            added += 1
    return added
