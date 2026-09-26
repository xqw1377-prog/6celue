from strategy_research.iqta_maps.profit_ledger.dedupe import book_row_key, exchange_income_row_key


def test_exchange_keys_stable():
    row = {"symbol": "ETHUSDT", "trade_id": "1", "tran_id": 9, "ts": 100.0}
    assert exchange_income_row_key(row, account_scope="a") == exchange_income_row_key(row, account_scope="a")
    assert exchange_income_row_key(row, account_scope="a") != exchange_income_row_key(row, account_scope="b")


def test_book_row_key_matches_income_shape():
    book = {"symbol": "XMRUSDT", "trade_id": "557", "tran_id": 902, "ts": 1789837226.0, "realized": -0.1}
    k = book_row_key(book, account_scope="live")
    assert "XMRUSDT" in k
