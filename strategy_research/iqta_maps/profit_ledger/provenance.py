"""Source contract for exchange_trade_book — name does not imply reconcile-closed."""

from __future__ import annotations

from typing import Any

EXCHANGE_TRADE_BOOK_PROVENANCE: dict[str, Any] = {
    "artifact": "state_live/exchange_trade_book.jsonl",
    "is_raw_exchange_fill_tape": False,
    "is_local_derivation": True,
    "claimed_origin": (
        "Heartbeat copies Binance /fapi/v1/income REALIZED_PNL rows from "
        "wallet_day_ledger.exchange_income.realized_rows via upsert_realized_from_ledger."
    ),
    "raw_api": "GET /fapi/v1/income (signed)",
    "pagination": {
        "wallet_fetch": "engine.wallet_ledger.fetch_day_income → get_income(limit=1000, page_limit=30)",
        "book_file": "append-only local jsonl; the book itself is not paginated",
        "truncation_risk": "If a UTC+8 day exceeds 30 pages of income, later rows may be missing.",
    },
    "partial_fills": (
        "Each REALIZED_PNL income row is a cash event at fill granularity. "
        "The book does not reconstruct position lots or remaining quantity."
    ),
    "duplicate_import": (
        "upsert key = symbol|trade_id|tran_id|ts; a second import of the same ledger adds 0 rows."
    ),
    "does_not_include": ["COMMISSION", "FUNDING_FEE", "TRANSFER", "userTrades qty/price"],
    "reconcile_closed": False,
    "priority_role": "preferred realized_gross source when present; not proof of a closed account",
}


def provenance_block() -> dict[str, Any]:
    return dict(EXCHANGE_TRADE_BOOK_PROVENANCE)
