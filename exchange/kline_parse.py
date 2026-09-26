"""USDM kline volume: always Binance kline[5] base asset volume.

demo-fapi.binance.com / testnet.binancefuture.com return a kline[5] that is
5x-10000x production fapi.binance.com. rest_init must never treat quote
volume (kline[7] / quote_volume / q) as the omega bar volume.
"""
from __future__ import annotations

from typing import Any


KLINE_BASE_VOLUME_IDX = 5
KLINE_QUOTE_VOLUME_IDX = 7


def parse_usdm_rest_kline(k: list[Any]) -> dict[str, Any] | None:
    """Map a Binance USDM REST kline array. volume is k[5], never k[7]."""
    if not isinstance(k, list) or len(k) < 9:
        return None
    try:
        return {
            "timestamp": int(k[0]),
            "open": float(k[1]),
            "high": float(k[2]),
            "low": float(k[3]),
            "close": float(k[4]),
            "volume": float(k[KLINE_BASE_VOLUME_IDX]),
            "close_time": int(k[6]),
            "quote_volume": float(k[KLINE_QUOTE_VOLUME_IDX]),
            "trades": int(k[8]),
        }
    except (TypeError, ValueError, IndexError):
        return None


def kline_base_volume(kline: dict[str, Any] | None) -> float:
    """Bar volume for omega/HTF: dict volume/v only. Never quote_volume/q."""
    if not isinstance(kline, dict):
        return 0.0
    for key in ("volume", "v"):
        if key not in kline:
            continue
        raw = kline.get(key)
        if raw is None or raw == "":
            continue
        try:
            return float(raw)
        except (TypeError, ValueError):
            return 0.0
    return 0.0
