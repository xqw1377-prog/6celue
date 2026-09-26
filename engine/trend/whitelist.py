"""Trend executable universe. BTC stays observer-only unless explicitly allowed."""
from __future__ import annotations

import os
from typing import Iterable

from engine.orthogonal.constants import btc_new_opens_allowed, is_btc_symbol

BTC = "BTCUSDT"
CORE = ("ETHUSDT", "BNBUSDT", "SOLUSDT")


def _split_env(name: str) -> list[str]:
    raw = str(os.environ.get(name, "") or "")
    return [x.strip().upper() for x in raw.split(",") if x.strip()]


def trend_only_whitelist() -> list[str]:
    extra = _split_env("V5_TREND_ONLY_SYMBOLS")
    out: list[str] = []
    if btc_new_opens_allowed():
        out.append(BTC)
    for s in extra:
        su = str(s or "").upper()
        if not su or su in out:
            continue
        if is_btc_symbol(su) and not btc_new_opens_allowed():
            continue
        out.append(su)
    return out


def trend_trade_symbols(agents: Iterable[str] | None = None) -> list[str]:
    """Agents plus TREND_ONLY. BTC is tradable only with V5_ALLOW_BTC_TRADING=1."""
    out: list[str] = []
    for s in list(agents or []) + trend_only_whitelist():
        su = str(s or "").upper()
        if su and su not in out:
            out.append(su)
    if btc_new_opens_allowed():
        if BTC not in out:
            out.insert(0, BTC)
    else:
        out = [s for s in out if not is_btc_symbol(s)]
    return out


def btc_is_executable(agents: Iterable[str] | None) -> bool:
    """True when a BTC agent exists (observer or tradable). Not an open permit."""
    keys = {str(s).upper() for s in (agents or [])}
    return BTC in keys or any(is_btc_symbol(s) for s in keys)
