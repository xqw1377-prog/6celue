"""
Physics Engine (E01): displacement, kappa, Omega calculations.

Computes the fundamental physical quantities from OHLCV kline data:
- entity: |close - open|
- kappa: sum(entity, 480) / sum(volume, 480)
- d_theory: volume * kappa (theoretical displacement)
- Omega: entity / d_theory (dimensionless pressure ratio)
"""

from __future__ import annotations

from dataclasses import dataclass, field

import numpy as np
import pandas as pd

from core.truth import (
    ATR_MULTIPLIER,
    ATR_PERIOD,
    BARS_24H_ON_3M,
    BARS_4H_ON_3M,
    KAPPA_SHORT_BARS,
)


@dataclass
class PhysicsSnapshot:
    """A single bar's physics state."""
    timestamp: int = 0
    open_price: float = 0.0
    high: float = 0.0
    low: float = 0.0
    close: float = 0.0
    volume: float = 0.0
    entity: float = 0.0
    kappa: float = 0.0
    d_theory: float = 0.0
    omega: float = 0.0
    entity_avg_24h: float = 0.0
    vol_mean_24h: float = 0.0
    h_max_4h: float = 0.0
    l_min_4h: float = 0.0
    kappa_roll_mean: float = 0.0
    kappa_mean_short: float = 0.0
    kappa_momentum: float = 0.0
    omega_roll_mean_5: float = 0.0
    atr_14: float = 0.0


class PhysicsEngine:
    """
    Maintains a rolling window of OHLCV bars and computes physics quantities.
    Designed for real-time streaming: call `update(bar)` on each new kline.
    """

    def __init__(self, window_size: int = BARS_24H_ON_3M + 10) -> None:
        self._window_size = window_size
        self._bars: list[dict] = []
        self._latest: PhysicsSnapshot | None = None

    @property
    def latest(self) -> PhysicsSnapshot | None:
        return self._latest

    @property
    def bar_count(self) -> int:
        return len(self._bars)

    def update(self, bar: dict) -> PhysicsSnapshot:
        """
        Ingest a new OHLCV bar and recompute physics.

        bar keys: open, high, low, close, volume, timestamp
        """
        self._bars.append({
            "timestamp": int(bar.get("timestamp", 0)),
            "open": float(bar["open"]),
            "high": float(bar["high"]),
            "low": float(bar["low"]),
            "close": float(bar["close"]),
            "volume": float(bar["volume"]),
        })

        # Trim to window
        if len(self._bars) > self._window_size:
            self._bars = self._bars[-self._window_size:]

        snap = self._compute()
        self._latest = snap
        return snap

    def _compute(self) -> PhysicsSnapshot:
        n = len(self._bars)
        cur = self._bars[-1]

        o = cur["open"]
        h = cur["high"]
        lo = cur["low"]
        c = cur["close"]
        v = cur["volume"]
        entity = abs(c - o)

        # --- kappa: sum(entity, 480) / sum(volume, 480) ---
        w24 = min(n, BARS_24H_ON_3M)
        recent = self._bars[-w24:]

        entity_sum = sum(abs(b["close"] - b["open"]) for b in recent)
        vol_sum = sum(b["volume"] for b in recent)
        kappa = entity_sum / vol_sum if vol_sum > 0 else 0.0

        # --- d_theory and Omega ---
        d_theory = v * kappa
        omega = entity / d_theory if d_theory > 0 else 0.0

        # --- 24h averages ---
        entity_avg_24h = entity_sum / w24 if w24 > 0 else 0.0
        vol_mean_24h = vol_sum / w24 if w24 > 0 else 0.0

        # --- 4H spatial anchors (shift(1) then rolling) ---
        w4h = min(n - 1, BARS_4H_ON_3M)
        h_max_4h = 0.0
        l_min_4h = float("inf")
        if w4h > 0:
            shifted = self._bars[-(w4h + 1):-1]
            h_max_4h = max(b["high"] for b in shifted)
            l_min_4h = min(b["low"] for b in shifted)
        else:
            h_max_4h = h
            l_min_4h = lo

        # --- kappa rolling mean (480 bars) ---
        kappa_roll_mean = kappa  # Simplified: use current kappa as proxy

        # --- kappa short probe (5 bars) ---
        w_short = min(n, KAPPA_SHORT_BARS)
        short_bars = self._bars[-w_short:]
        short_entity_sum = sum(abs(b["close"] - b["open"]) for b in short_bars)
        short_vol_sum = sum(b["volume"] for b in short_bars)
        kappa_short = short_entity_sum / short_vol_sum if short_vol_sum > 0 else 0.0
        kappa_momentum = kappa_short - kappa

        # --- omega rolling mean (5 bars) ---
        w5 = min(n, 5)
        omega_vals: list[float] = []
        for b in self._bars[-w5:]:
            b_entity = abs(b["close"] - b["open"])
            b_dt = b["volume"] * kappa
            b_omega = b_entity / b_dt if b_dt > 0 else 0.0
            omega_vals.append(b_omega)
        omega_roll_mean_5 = float(np.mean(omega_vals)) if omega_vals else 0.0

        # --- ATR(14) ---
        atr_14 = self._compute_atr(ATR_PERIOD)

        return PhysicsSnapshot(
            timestamp=cur["timestamp"],
            open_price=o,
            high=h,
            low=lo,
            close=c,
            volume=v,
            entity=entity,
            kappa=kappa,
            d_theory=d_theory,
            omega=omega,
            entity_avg_24h=entity_avg_24h,
            vol_mean_24h=vol_mean_24h,
            h_max_4h=h_max_4h,
            l_min_4h=l_min_4h,
            kappa_roll_mean=kappa_roll_mean,
            kappa_mean_short=kappa_short,
            kappa_momentum=kappa_momentum,
            omega_roll_mean_5=omega_roll_mean_5,
            atr_14=atr_14,
        )

    def _compute_atr(self, period: int) -> float:
        """Compute Average True Range over the last `period` bars."""
        n = len(self._bars)
        if n < 2:
            return 0.0

        count = min(n - 1, period)
        tr_values: list[float] = []
        for i in range(n - count, n):
            cur_bar = self._bars[i]
            prev_bar = self._bars[i - 1]
            tr = max(
                cur_bar["high"] - cur_bar["low"],
                abs(cur_bar["high"] - prev_bar["close"]),
                abs(cur_bar["low"] - prev_bar["close"]),
            )
            tr_values.append(tr)

        return float(np.mean(tr_values)) if tr_values else 0.0

    def get_recent_omegas(self, count: int = 5) -> list[float]:
        """Return the last N omega values for trend analysis."""
        n = len(self._bars)
        kappa = self._latest.kappa if self._latest else 0.0
        result: list[float] = []
        for b in self._bars[-min(n, count):]:
            b_entity = abs(b["close"] - b["open"])
            b_dt = b["volume"] * kappa
            result.append(b_entity / b_dt if b_dt > 0 else 0.0)
        return result
