"""rest_init 3m volume must be Binance kline[5] base volume, not quote/demo-fapi."""
from __future__ import annotations

import asyncio

from exchange.binance_client import FUTURES_BASE_URL, BinanceClient
from exchange.kline_parse import kline_base_volume, parse_usdm_rest_kline


# Production fapi BCHUSDT 3m 2026-08-24 09:54 UTC (audit bar).
PROD_BCH_3M = [
    1787565240000,
    "270.57",
    "270.88",
    "270.35",
    "270.35",
    "213.108",
    1787565419999,
    "57681.41492",
    871,
    "88.190",
    "23874.00128",
    "0",
]
# demo-fapi / testnet same timestamp: OHLC similar, volume ~10213x (not quote).
DEMO_BCH_3M = [
    1787565240000,
    "270.57",
    "270.70",
    "270.56",
    "270.56",
    "2176557.715",
    1787565419999,
    "589008401.52268",
    1161,
    "0",
    "0",
    "0",
]


def _omega(amps: list[float], vols: list[float]) -> float:
    kappa = sum(amps) / sum(vols)
    return amps[-1] / (vols[-1] * kappa)


def test_parse_fixture_equals_binance_volume_field():
    parsed = parse_usdm_rest_kline(PROD_BCH_3M)
    assert parsed is not None
    assert parsed["volume"] == 213.108
    assert parsed["quote_volume"] == 57681.41492
    # quote/base ~ price (~271), the 221x mix-up the audit measured
    assert abs(parsed["quote_volume"] / parsed["volume"] - 270.67) < 1.0
    assert parsed["volume"] != parsed["quote_volume"]


def test_parse_never_assigns_quote_index_to_volume():
    raw = list(PROD_BCH_3M)
    parsed = parse_usdm_rest_kline(raw)
    assert parsed is not None
    assert parsed["volume"] == float(raw[5])
    assert parsed["volume"] != float(raw[7])
    assert parsed["quote_volume"] == float(raw[7])


def test_kline_base_volume_ignores_quote_keys():
    assert kline_base_volume({"quote_volume": 57681.41492, "q": 57681.41492, "quoteVolume": 57681.41492}) == 0.0
    assert kline_base_volume({"volume": 213.108, "quote_volume": 57681.41492, "q": 999.0}) == 213.108
    assert kline_base_volume({"v": 213.108, "q": 57681.41492}) == 213.108


def test_rest_init_quote_volume_does_not_enter_omega_as_221x():
    """A rest_init bar carrying inflated quote must not become 221x window volume."""
    parsed = parse_usdm_rest_kline(PROD_BCH_3M)
    assert parsed is not None
    base = kline_base_volume(parsed)
    quote = float(parsed["quote_volume"])
    assert base == 213.108
    ratio = quote / base
    assert 200.0 < ratio < 400.0  # price-like; this is the 221x failure mode
    # 479 correct history + last bar if wrongly using quote as volume
    amps = [0.21] * 480
    vols_ok = [base] * 480
    vols_polluted = [quote] * 479 + [base]
    omega_ok = _omega(amps, vols_ok)
    omega_bad = _omega(amps, vols_polluted)
    assert abs(omega_ok - 1.0) < 1e-9
    assert omega_bad > 200.0  # ~221x
    # rest_init path uses parse + kline_base_volume, so window stays omega~1
    rest_init_vols = [kline_base_volume(parsed) for _ in range(480)]
    assert _omega(amps, rest_init_vols) == omega_ok
    assert _omega(amps, rest_init_vols) * 50 < omega_bad


def test_get_klines_demo_uses_production_fapi_and_k5_volume():
    client = BinanceClient(demo=True)
    captured: dict[str, object] = {}

    async def fake_request(method, path, params=None, signed=False, _retried_after_sync=False, base_url=None, pool=None):
        captured["method"] = method
        captured["path"] = path
        captured["base_url"] = base_url
        captured["params"] = dict(params or {})
        return [PROD_BCH_3M]

    client._request = fake_request  # type: ignore[method-assign]
    rows = asyncio.run(client.get_klines("BCHUSDT", interval="3m", limit=1))
    assert captured["path"] == "/fapi/v1/klines"
    assert captured["base_url"] == FUTURES_BASE_URL
    assert "demo-fapi" not in str(captured["base_url"])
    assert "testnet" not in str(captured["base_url"])
    assert len(rows) == 1
    assert rows[0]["volume"] == 213.108
    assert rows[0]["quote_volume"] == 57681.41492
    assert rows[0]["volume"] * 200 < rows[0]["quote_volume"]


def test_demo_host_kline_is_not_used_as_canonical_volume():
    """Document the watermark: demo-fapi k[5] is 10000x prod, not a field swap."""
    prod = parse_usdm_rest_kline(PROD_BCH_3M)
    demo = parse_usdm_rest_kline(DEMO_BCH_3M)
    assert prod is not None and demo is not None
    assert demo["volume"] / prod["volume"] > 1000.0
    # Parser is honest about whatever host returned; the client must not hit demo.
    assert client_public_kline_host_is_prod()


def client_public_kline_host_is_prod() -> bool:
    c = BinanceClient(demo=True, testnet=False)
    return c._public_kline_base_url() == FUTURES_BASE_URL
