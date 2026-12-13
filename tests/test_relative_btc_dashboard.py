from dashboard.relative_btc_view import fresh_rows_by_symbol


def test_stale_matrix_is_not_shown_on_cards():
    doc = {
        "minute_ms": 1_000,
        "rows": [
            {"symbol": "ENAUSDT", "quality": {"status": "OK"}, "relative_pp": {"15m": 1.0}},
        ],
    }
    assert fresh_rows_by_symbol(doc, now_ms=200_000, max_age_ms=180_000) == {}


def test_fresh_matrix_hides_missing_rows_only():
    doc = {
        "minute_ms": 100_000,
        "rows": [
            {"symbol": "ENAUSDT", "quality": {"status": "OK"}},
            {"symbol": "WLDUSDT", "quality": {"status": "MISSING"}},
        ],
    }
    rows = fresh_rows_by_symbol(doc, now_ms=120_000)
    assert list(rows) == ["ENAUSDT"]


def test_future_matrix_is_not_shown_on_cards():
    doc = {
        "minute_ms": 200_000,
        "rows": [{"symbol": "ENAUSDT", "quality": {"status": "OK"}}],
    }
    assert fresh_rows_by_symbol(doc, now_ms=100_000) == {}

