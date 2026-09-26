"""Exchange income book is the close truth, not trades.jsonl."""

from engine.exchange_trade_book import load_keys, upsert_realized_from_ledger


def test_upsert_dedupes_realized_rows(tmp_path):
    ledger = {
        "day": "2026-08-27",
        "exchange_income": {
            "realized_rows": [
                {
                    "ts": 100.0,
                    "symbol": "XMRUSDT",
                    "amount": -12.5,
                    "trade_id": "1",
                    "tran_id": 9,
                },
                {
                    "ts": 200.0,
                    "symbol": "TAOUSDT",
                    "amount": -8.0,
                    "trade_id": "2",
                    "tran_id": 10,
                },
            ]
        },
    }
    assert upsert_realized_from_ledger(tmp_path, ledger) == 2
    assert upsert_realized_from_ledger(tmp_path, ledger) == 0
    keys = load_keys(tmp_path / "exchange_trade_book.jsonl")
    assert len(keys) == 2
