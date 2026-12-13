"""Research-only synchronized 1m matrix versus BTC."""
from __future__ import annotations

import asyncio
import json

from engine.orthogonal import relative_btc_matrix as matrix_mod
from engine.orthogonal.relative_btc_matrix import (
    BAR_MS,
    RelativeBtcMatrix,
    _fetch_rows_with_retry,
    run_research_loop,
    write_frame,
)


def _rows(multiplier: float, *, n: int = 301, start: float = 100.0):
    out = []
    price = start
    ts0 = 1_700_000_000_000
    for i in range(n):
        price *= multiplier
        ts = ts0 + i * BAR_MS
        out.append({
            "timestamp": ts,
            "close_time": ts + BAR_MS - 1,
            "close": price,
            "quote_volume": 1_000.0 + i,
        })
    return out


def test_matrix_uses_same_minute_and_excludes_btc_from_trade_pool():
    matrix = RelativeBtcMatrix(trade_symbols=["BTCUSDT", "ENAUSDT", "WLDUSDT"])
    btc = _rows(1.0002)
    ena = _rows(1.0004, start=50.0)
    wld = _rows(1.0001, start=25.0)
    matrix.ingest("BTCUSDT", btc)
    matrix.ingest("ENAUSDT", ena)
    matrix.ingest("WLDUSDT", wld)

    target = int(btc[-1]["timestamp"])
    frame = matrix.build_frame(target_ms=target, now_ms=target + BAR_MS)
    by_symbol = {row["symbol"]: row for row in frame["rows"]}

    assert frame["benchmark"] == "BTCUSDT"
    assert frame["trade_symbols"] == ["ENAUSDT", "WLDUSDT"]
    assert frame["trade_symbol_count"] == 2
    assert frame["research_only"] is True
    assert frame["grants_entry_permission"] is False
    assert by_symbol["ENAUSDT"]["relative_pp"]["15m"] > 0
    assert by_symbol["WLDUSDT"]["relative_pp"]["15m"] < 0
    assert by_symbol["ENAUSDT"]["rank"]["15m"] == 1
    assert by_symbol["ENAUSDT"]["selection"]["long_priority_rank"] == 1
    assert by_symbol["WLDUSDT"]["selection"]["short_priority_rank"] == 1
    assert by_symbol["ENAUSDT"]["selection"]["creates_open_permission"] is False


def test_missing_exact_window_is_unknown_not_interpolated():
    matrix = RelativeBtcMatrix(trade_symbols=["ENAUSDT"])
    btc = _rows(1.001)
    ena = _rows(1.002)
    target = int(ena[-1]["timestamp"])
    missing_start = target - 15 * BAR_MS
    ena = [row for row in ena if int(row["timestamp"]) != missing_start]
    matrix.ingest("BTCUSDT", btc)
    matrix.ingest("ENAUSDT", ena)

    row = matrix.build_frame(target_ms=target)["rows"][0]
    assert row["returns_pct"]["15m"] is None
    assert row["relative_pp"]["15m"] is None
    assert row["quality"]["status"] == "PARTIAL"
    assert "15m" in row["quality"]["missing_windows"]


def test_frame_writer_keeps_latest_and_daily_history(tmp_path):
    matrix = RelativeBtcMatrix(trade_symbols=["ENAUSDT"])
    btc = _rows(1.001)
    ena = _rows(1.002)
    matrix.ingest("BTCUSDT", btc)
    matrix.ingest("ENAUSDT", ena)
    frame = matrix.build_frame(target_ms=int(btc[-1]["timestamp"]))

    write_frame(tmp_path, frame)
    latest = json.loads(
        (tmp_path / "relative_btc_matrix_1m_latest.json").read_text(encoding="utf-8")
    )
    assert latest["schema"] == "relative_btc_matrix_1m_v1"
    history = list((tmp_path / "relative_btc_matrix_1m").glob("*.jsonl"))
    assert len(history) == 1
    assert len(history[0].read_text(encoding="utf-8").splitlines()) == 1


def test_live_selection_is_disclosed_but_never_grants_permission(monkeypatch):
    monkeypatch.setenv("V5_RS_MATRIX_LIVE_SELECTION", "1")
    matrix = RelativeBtcMatrix(trade_symbols=["ENAUSDT"])
    btc = _rows(1.0002)
    ena = _rows(1.0004)
    matrix.ingest("BTCUSDT", btc)
    matrix.ingest("ENAUSDT", ena)
    frame = matrix.build_frame(target_ms=int(btc[-1]["timestamp"]))
    assert frame["research_only"] is False
    assert frame["opens_affected"] is True
    assert frame["grants_entry_permission"] is False
    assert frame["rows"][0]["selection"]["creates_open_permission"] is False


def test_partial_startup_history_keeps_requesting_backfill():
    matrix = RelativeBtcMatrix(trade_symbols=["ENAUSDT"])
    matrix.ingest("ENAUSDT", _rows(1.001, n=10))
    assert matrix.fetch_limit("ENAUSDT", boot=False) == 300
    matrix.ingest("ENAUSDT", _rows(1.001, n=250))
    assert matrix.fetch_limit("ENAUSDT", boot=False) == 3


def test_research_loop_retries_after_network_failure(tmp_path, monkeypatch):
    class Small(RelativeBtcMatrix):
        def __init__(self, *, trade_symbols=None):
            super().__init__(trade_symbols=["ENAUSDT"])

    monkeypatch.setattr(matrix_mod, "RelativeBtcMatrix", Small)
    writes = {"n": 0}
    real_write = matrix_mod.write_frame

    def flaky_write(state_dir, frame):
        writes["n"] += 1
        if writes["n"] == 1:
            raise OSError("network down")
        real_write(state_dir, frame)

    monkeypatch.setattr(matrix_mod, "write_frame", flaky_write)

    def fetcher(*_args, **_kwargs):
        return _rows(1.001, n=30)

    async def main():
        task = asyncio.create_task(
            run_research_loop(state_dir=tmp_path, fetcher=fetcher, testnet=False)
        )
        for _ in range(40):
            await asyncio.sleep(0.25)
            if (tmp_path / "relative_btc_matrix_1m_latest.json").exists():
                break
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    asyncio.run(main())
    assert writes["n"] >= 2
    latest = json.loads(
        (tmp_path / "relative_btc_matrix_1m_latest.json").read_text(encoding="utf-8")
    )
    assert latest["schema"] == "relative_btc_matrix_1m_v1"


def test_startup_backfill_retries_transient_empty_response():
    calls = 0

    def fetcher(*_args, **_kwargs):
        nonlocal calls
        calls += 1
        return [] if calls == 1 else _rows(1.001, n=300)

    rows = asyncio.run(
        _fetch_rows_with_retry(
            fetcher=fetcher,
            symbol="ETHUSDT",
            limit=300,
            testnet=False,
            sem=asyncio.Semaphore(1),
        )
    )
    assert calls == 2
    assert len(rows) == 300

