"""Stale local parquet tail must trigger venue get_klines merge."""
from __future__ import annotations

import asyncio

from engine.live.kline_warmup import (
    last_completed_event_ts_ms,
    local_klines_need_rest_refresh,
    merge_klines_by_ts,
    rest_refresh_stale_local_klines,
)
from engine.orthogonal.btc_quality import BAR_3M_MS, stale_ms


def _bar(ts: int, close: float = 1.0) -> dict:
    return {"timestamp": int(ts), "open": close, "high": close, "low": close, "close": close, "volume": 1.0}


def test_stale_parquet_tail_needs_rest(monkeypatch):
    monkeypatch.delenv("V5_ORTHO_BTC_STALE_MS", raising=False)
    last_open = 1_787_328_000_000  # 2026-08-22 00:00 CST
    local = [_bar(last_open - 180_000), _bar(last_open)]
    now_ms = last_open + 46 * 3600 * 1000
    assert last_completed_event_ts_ms(local) == last_open + BAR_3M_MS
    assert local_klines_need_rest_refresh(local, now_ms=now_ms) is True
    assert (now_ms - last_completed_event_ts_ms(local)) > stale_ms()


def test_fresh_parquet_tail_skips_rest(monkeypatch):
    monkeypatch.delenv("V5_ORTHO_BTC_STALE_MS", raising=False)
    now_ms = 1_787_495_940_000
    last_open = now_ms - BAR_3M_MS
    local = [_bar(last_open)]
    assert local_klines_need_rest_refresh(local, now_ms=now_ms) is False


def test_merge_rest_replaces_and_appends_tail():
    local = [_bar(1_000, 10.0), _bar(1_180_000, 11.0)]
    rest = [_bar(1_180_000, 11.5), _bar(1_360_000, 12.0)]
    merged = merge_klines_by_ts(local, rest, limit=10)
    assert [k["timestamp"] for k in merged] == [1_000, 1_180_000, 1_360_000]
    assert merged[1]["close"] == 11.5


class _FakeClient:
    def __init__(self) -> None:
        self.calls: list[tuple[str, str, int]] = []

    async def get_klines(self, symbol: str, interval: str = "3m", limit: int = 500):
        self.calls.append((symbol, interval, int(limit)))
        if interval == "3m":
            return [_bar(1_787_495_760_000, 99.0)]
        return [_bar(1_787_494_800_000, 98.0)]


def test_stale_parquet_triggers_get_klines(monkeypatch):
    monkeypatch.delenv("V5_ORTHO_BTC_STALE_MS", raising=False)
    last_open = 1_787_328_000_000
    local = [_bar(last_open, 80.0)]
    now_ms = last_open + 46 * 3600 * 1000
    client = _FakeClient()
    merged3, merged1, did = asyncio.run(
        rest_refresh_stale_local_klines(
            client,
            "BTCUSDT",
            local,
            [_bar(last_open - 3_600_000, 79.0)],
            limit_3m=1500,
            limit_1h=24,
            now_ms=now_ms,
        )
    )
    assert did is True
    assert client.calls == [("BTCUSDT", "3m", 1500), ("BTCUSDT", "1h", 24)]
    assert merged3[-1]["timestamp"] == 1_787_495_760_000
    assert merged3[-1]["close"] == 99.0
    assert merged1[-1]["timestamp"] == 1_787_494_800_000


def test_fresh_parquet_does_not_call_get_klines(monkeypatch):
    monkeypatch.delenv("V5_ORTHO_BTC_STALE_MS", raising=False)
    now_ms = 1_787_495_940_000
    local = [_bar(now_ms - BAR_3M_MS, 80.0)]
    client = _FakeClient()
    merged3, _merged1, did = asyncio.run(
        rest_refresh_stale_local_klines(
            client,
            "ETHUSDT",
            local,
            None,
            limit_3m=1500,
            limit_1h=24,
            now_ms=now_ms,
            refresh_1h=False,
        )
    )
    assert did is False
    assert client.calls == []
    assert merged3[-1]["timestamp"] == now_ms - BAR_3M_MS
