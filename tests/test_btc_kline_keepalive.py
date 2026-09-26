from engine.live.orchestrator import _closed_kline_from_tail


def test_closed_kline_from_tail_skips_forming_bar():
    now = 1_000_000
    rows = [
        {"timestamp": 100, "close_time": now - 181_000, "close": 1.0},
        {"timestamp": 200, "close_time": now + 60_000, "close": 2.0},
    ]
    got = _closed_kline_from_tail(rows, now_ms=now)
    assert got is not None
    assert got["timestamp"] == 100


def test_closed_kline_from_tail_empty():
    assert _closed_kline_from_tail([], now_ms=1_000_000) is None
    assert _closed_kline_from_tail(None, now_ms=1_000_000) is None
