"""Dedup keys for exchange income — wallet rows and trade book must not double-count."""

from __future__ import annotations

from typing import Any


def exchange_income_row_key(row: dict[str, Any], *, account_scope: str = "default") -> str:
    return "|".join(
        [
            str(account_scope or "default"),
            str(row.get("symbol") or "").upper(),
            str(row.get("income_type") or row.get("type") or "REALIZED_PNL"),
            str(row.get("trade_id") or row.get("info") or ""),
            str(row.get("tran_id") or ""),
            str(row.get("ts") or ""),
        ]
    )


def book_row_key(row: dict[str, Any], *, account_scope: str = "default") -> str:
    return exchange_income_row_key(
        {
            "symbol": row.get("symbol"),
            "income_type": row.get("income_type") or "REALIZED_PNL",
            "trade_id": row.get("trade_id"),
            "tran_id": row.get("tran_id"),
            "ts": row.get("ts"),
        },
        account_scope=account_scope,
    )
