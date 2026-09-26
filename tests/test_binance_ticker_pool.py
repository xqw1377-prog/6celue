import asyncio

from exchange.binance_client import BinanceClient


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
