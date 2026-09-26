"""Read-only loaders — never write to state_live."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Iterator


def iter_jsonl(path: Path) -> Iterator[dict[str, Any]]:
    if not path.exists():
        return
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        s = line.strip()
        if not s:
            continue
        try:
            obj = json.loads(s)
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict):
            yield obj


def load_wallet_day_ledger(state_dir: Path) -> dict[str, Any] | None:
    p = state_dir / "wallet_day_ledger.json"
    if not p.exists():
        return None
    try:
        obj = json.loads(p.read_text(encoding="utf-8"))
        return obj if isinstance(obj, dict) else None
    except (OSError, json.JSONDecodeError):
        return None


def load_local_trades(state_dir: Path) -> list[dict[str, Any]]:
    return list(iter_jsonl(state_dir / "trades.jsonl"))


def load_exchange_trade_book(state_dir: Path) -> list[dict[str, Any]]:
    return list(iter_jsonl(state_dir / "exchange_trade_book.jsonl"))
