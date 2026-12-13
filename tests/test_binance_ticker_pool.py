import asyncio

import pytest

from exchange.binance_client import BinanceClient, BinanceRequestError


def test_24hr_tickers_use_dedicated_pool(monkeypatch):
    client = BinanceClient()
    seen = {}

    async def fake_request(method, path, params=None, **kwargs):
        seen.update(method=method, path=path, params=params, pool=kwargs.get("pool"))
        return [{"symbol": "BTCUSDT", "lastPrice": "1", "priceChange": "0",
                 "priceChangePercent": "0", "volume": "1", "quoteVolume": "1"}]

    monkeypatch.setattr(client, "_request", fake_request)
    result = asyncio.run(client.get_24hr_tickers(["BTCUSDT"]))

    assert seen["pool"] == "ticker"
    assert result["BTCUSDT"]["lastPrice"] == 1.0
    assert client._sem_for("ticker") is client._sem_ticker


def test_418_ban_timestamp_arms_shared_cooldown():
    old_until = BinanceClient._shared_rate_limit_until_s
    old_reason = BinanceClient._shared_rate_limit_reason
    try:
        remaining = BinanceClient._note_rate_limit(
            418,
            {"code": -1003, "msg": "IP banned until 2000000000000"},
            now=1_999_999_000.0,
        )
        assert remaining == pytest.approx(1000.0)
        assert BinanceClient._shared_rate_limit_reason == "HTTP_418"
    finally:
        BinanceClient._shared_rate_limit_until_s = old_until
        BinanceClient._shared_rate_limit_reason = old_reason


def test_known_ban_short_circuits_without_network():
    old_until = BinanceClient._shared_rate_limit_until_s
    old_reason = BinanceClient._shared_rate_limit_reason
    client = BinanceClient()
    client._session = object()  # type: ignore[assignment]
    try:
        BinanceClient._shared_rate_limit_until_s = 2_000_000_000.0
        BinanceClient._shared_rate_limit_reason = "HTTP_418"
        with pytest.raises(BinanceRequestError, match="RATE_LIMIT_COOLDOWN"):
            asyncio.run(client._request("GET", "/fapi/v2/account", signed=True))
    finally:
        client._session = None
        BinanceClient._shared_rate_limit_until_s = old_until
        BinanceClient._shared_rate_limit_reason = old_reason
