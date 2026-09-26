"""Incremental Wilder ADX / +DI / -DI (period 14, matches backtest.precompute)."""

from __future__ import annotations

import math


class AdxWilder:
    __slots__ = (
        "period",
        "_n",
        "_tr_sum",
        "_plus_sum",
        "_minus_sum",
        "_ema_tr",
        "_ema_plus",
        "_ema_minus",
        "_adx",
        "_prev_high",
        "_prev_low",
        "_prev_close",
    )

    def __init__(self, period: int = 14) -> None:
        self.period = max(2, int(period))
        self._n = 0
        self._tr_sum = 0.0
        self._plus_sum = 0.0
        self._minus_sum = 0.0
        self._ema_tr = 0.0
        self._ema_plus = 0.0
        self._ema_minus = 0.0
        self._adx = float("nan")
        self._prev_high = float("nan")
        self._prev_low = float("nan")
        self._prev_close = float("nan")

    def update(self, high: float, low: float, close: float) -> tuple[float, float, float]:
        """Returns (adx, pdi, mdi); nan until warmed up."""
        h, lo, c = float(high), float(low), float(close)
        if self._n == 0:
            self._prev_high, self._prev_low, self._prev_close = h, lo, c
            self._n = 1
            return float("nan"), float("nan"), float("nan")

        tr = max(h - lo, abs(h - self._prev_close), abs(lo - self._prev_close))
        high_diff = h - self._prev_high
        low_diff = self._prev_low - lo
        plus_dm = high_diff if high_diff > low_diff and high_diff > 0 else 0.0
        minus_dm = low_diff if low_diff > high_diff and low_diff > 0 else 0.0

        self._prev_high, self._prev_low, self._prev_close = h, lo, c
        self._n += 1
        p = self.period
        mult = 1.0 / p

        if self._n <= p:
            self._tr_sum += tr
            self._plus_sum += plus_dm
            self._minus_sum += minus_dm
            if self._n < p:
                return float("nan"), float("nan"), float("nan")
            self._ema_tr = self._tr_sum / p
            self._ema_plus = self._plus_sum / p
            self._ema_minus = self._minus_sum / p
        else:
            self._ema_tr = self._ema_tr * (1 - mult) + tr * mult
            self._ema_plus = self._ema_plus * (1 - mult) + plus_dm * mult
            self._ema_minus = self._ema_minus * (1 - mult) + minus_dm * mult

        if self._ema_tr <= 0:
            return float("nan"), float("nan"), float("nan")

        pdi = (self._ema_plus / self._ema_tr) * 100.0
        mdi = (self._ema_minus / self._ema_tr) * 100.0
        di_sum = pdi + mdi
        if di_sum <= 0:
            return float("nan"), pdi, mdi
        dx = (abs(pdi - mdi) / di_sum) * 100.0
        if math.isnan(self._adx):
            self._adx = dx
        else:
            self._adx = self._adx * (1 - mult) + dx * mult
        return self._adx, pdi, mdi
