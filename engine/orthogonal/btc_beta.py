"""P2 rolling correlation / beta vs BTC. Env knobs. Does not change omega formula."""
from __future__ import annotations

import math
from collections import deque
from typing import Any

from engine.orthogonal.constants import (
    CORR_HIGH,
    CORR_LOW,
    CORR_MID,
    env_float,
    env_int,
    is_btc_symbol,
)


def _safe(v: Any, default: float = 0.0) -> float:
    try:
        x = float(v)
    except (TypeError, ValueError):
        return default
    if math.isnan(x) or math.isinf(x):
        return default
    return x


def _corr_beta(xs: list[float], ys: list[float]) -> tuple[float, float]:
    n = min(len(xs), len(ys))
    if n < 8:
        return 0.0, 0.0
    x = xs[-n:]
    y = ys[-n:]
    mx = sum(x) / n
    my = sum(y) / n
    vxx = sum((a - mx) ** 2 for a in x)
    vyy = sum((b - my) ** 2 for b in y)
    vxy = sum((a - mx) * (b - my) for a, b in zip(x, y))
    if vxx <= 1e-18 or vyy <= 1e-18:
        return 0.0, 0.0
    corr = vxy / math.sqrt(vxx * vyy)
    beta = vxy / vxx
    return float(corr), float(beta)


class BtcBetaBook:
    def __init__(self) -> None:
        n = env_int("V5_ORTHO_CORR_WINDOW", 40)
        self._btc: deque[float] = deque(maxlen=n)
        self._coins: dict[str, deque[float]] = {}
        self._last_btc_ts: int = 0
        self._n = n

    def on_btc_ret(self, ret: float, ts_ms: int = 0) -> None:
        ts = int(ts_ms or 0)
        if ts and ts == self._last_btc_ts:
            return
        self._last_btc_ts = ts
        self._btc.append(_safe(ret))

    def on_coin_ret(self, symbol: str, ret: float) -> None:
        if is_btc_symbol(symbol):
            return
        s = str(symbol or "").upper()
        if not s:
            return
        buf = self._coins.get(s)
        if buf is None:
            buf = deque(maxlen=self._n)
            self._coins[s] = buf
        buf.append(_safe(ret))

    def stats(self, symbol: str) -> dict[str, Any]:
        s = str(symbol or "").upper()
        xs = list(self._btc)
        ys = list(self._coins.get(s) or [])
        corr, beta = _corr_beta(xs, ys)
        high = env_float("V5_ORTHO_CORR_HIGH", 0.75)
        mid = env_float("V5_ORTHO_CORR_MID", 0.40)
        ac = abs(corr)
        if ac >= high:
            bucket = CORR_HIGH
        elif ac >= mid:
            bucket = CORR_MID
        else:
            bucket = CORR_LOW
        return {"corr": corr, "beta": beta, "bucket": bucket, "n": min(len(xs), len(ys))}

    def to_persist(self) -> dict[str, Any]:
        return {
            "btc": list(self._btc),
            "coins": {k: list(v) for k, v in self._coins.items()},
            "last_btc_ts": self._last_btc_ts,
        }

    def load_persist(self, d: dict[str, Any] | None) -> None:
        d = d or {}
        n = self._n
        self._btc = deque([_safe(x) for x in (d.get("btc") or [])], maxlen=n)
        self._coins = {}
        for k, v in (d.get("coins") or {}).items():
            if is_btc_symbol(k):
                continue
            self._coins[str(k).upper()] = deque([_safe(x) for x in (v or [])], maxlen=n)
        self._last_btc_ts = int(d.get("last_btc_ts") or 0)
