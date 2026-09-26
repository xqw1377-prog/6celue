import asyncio
from unittest.mock import patch

from exchange.binance_client import BinanceClient, FUTURES_BASE_URL


class _FakeResp:
    def __init__(self, status: int, payload):
        self.status = status
        self._payload = payload

    async def json(self, content_type=None):
        return self._payload

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        return False


class _HangResp:
    async def __aenter__(self):
        await asyncio.sleep(30)
        return _FakeResp(200, {"serverTime": 1})

    async def __aexit__(self, *args):
        return False


class _FakeSession:
    def get(self, url, timeout=None):
        if "fapi.binance.com/" in str(url):
            return _HangResp()
        if "fapi2.binance.com/" in str(url) and url.endswith("/fapi/v1/time"):
            return _FakeResp(200, {"serverTime": 1_700_000_000_000})
        return _FakeResp(202, {})


def test_probe_skips_hung_canonical_and_requires_server_time():
    client = BinanceClient(api_key="k", api_secret="s")
    client._session = _FakeSession()  # type: ignore[assignment]
    assert client._base_url == FUTURES_BASE_URL
    asyncio.run(client._select_reachable_base_url())
    assert client._base_url == "https://fapi2.binance.com"


def test_probe_ignores_ping_like_empty_ok():
    class OnlyEmptyOk:
        def get(self, url, timeout=None):
            return _FakeResp(200, {})

    client = BinanceClient(api_key="k", api_secret="s")
    client._session = OnlyEmptyOk()  # type: ignore[assignment]
    with patch.dict("os.environ", {"BINANCE_FUTURES_BASE_URLS": "https://fapi.binance.com"}):
        asyncio.run(client._select_reachable_base_url())
    assert client._base_url == FUTURES_BASE_URL
