"""HTF warmup: initialize must feed _htf.on_bar with enough history."""

from __future__ import annotations

import os

import pytest

from engine.htf_structure import BARS_3M_72H, HtfStructureTracker
from engine.live.agent import V5TradingAgent
from engine.run_env_snapshot import history_klines_limit
from engine.trader import Bar, V4LiveTrader


def test_history_kline_limit_respects_htf_warmup(monkeypatch):
    monkeypatch.setenv("HISTORY_KLINES_LIMIT", "800")
    monkeypatch.setenv("V5_HTF_WARMUP_BARS", "1500")
    assert history_klines_limit(800) == 1500


def test_1500_3m_bars_do_not_claim_ema200_ready():
    htf = HtfStructureTracker()
    base_ts = 1_700_000_000_000
    for i in range(1500):
        c = 100.0 + i * 0.01
        htf.on_bar(
            timestamp=base_ts + i * 180_000,
            open_=c - 0.01,
            high=c + 0.02,
            low=c - 0.02,
            close=c,
            volume=1.0,
        )
    snap = htf.snapshot()
    assert snap.n_3m >= 1440
    assert snap.ready_72h is True
    assert snap.n_4h >= 3
    assert snap.ema200_ready is False
    assert snap.ready is False


def test_native_4h_seed_matures_ema200_without_double_counting_overlap():
    htf = HtfStructureTracker()
    boundary = 1_713_600_000_000  # aligned 4H boundary
    native = []
    for i in range(500):
        ts = boundary - (500 - i) * 14_400_000
        c = 80.0 + i * 0.05
        native.append(
            {"timestamp": ts, "open": c - 0.1, "high": c + 0.2,
             "low": c - 0.2, "close": c, "volume": 1.0}
        )
    assert htf.seed_from_native_4h(native, completed_through_ms=boundary) == 500
    ema_seeded = htf.snapshot().ema200_4h

    for i in range(1440):
        ts = boundary - 1440 * 180_000 + i * 180_000
        c = 104.0 + i * 0.001
        htf.on_bar(
            timestamp=ts, open_=c, high=c + 0.02, low=c - 0.02,
            close=c, volume=1.0,
        )
    snap = htf.snapshot()
    assert snap.native_4h_seeded == 500
    assert snap.n_4h == 500
    assert snap.ema200_ready is True
    assert snap.ready_72h is False  # exactly 1440 closes need one earlier anchor
    assert snap.ready is False
    assert snap.ema200_4h == ema_seeded

    c = 106.0
    htf.on_bar(
        timestamp=boundary, open_=c, high=c + 0.02, low=c - 0.02,
        close=c, volume=1.0,
    )
    assert htf.snapshot().n_4h == 500


def test_native_4h_seed_plus_72h_window_is_restart_stable():
    boundary = 1_713_600_000_000
    native = []
    for i in range(300):
        ts = boundary - (300 - i) * 14_400_000
        c = 90.0 + i * 0.03
        native.append(
            {"timestamp": ts, "open": c - 0.1, "high": c + 0.2,
             "low": c - 0.2, "close": c, "volume": 1.0}
        )
    bars = []
    for i in range(BARS_3M_72H + 1):
        ts = boundary - BARS_3M_72H * 180_000 + i * 180_000
        c = 98.0 + i * 0.001
        bars.append((ts, c))

    snapshots = []
    for _ in range(2):
        htf = HtfStructureTracker()
        htf.seed_from_native_4h(native, completed_through_ms=boundary)
        for ts, c in bars:
            htf.on_bar(
                timestamp=ts, open_=c, high=c + 0.02, low=c - 0.02,
                close=c, volume=1.0,
            )
        snapshots.append(htf.snapshot())
    assert snapshots[0].ready is True
    assert snapshots[0].direction == snapshots[1].direction
    assert snapshots[0].ema200_4h == snapshots[1].ema200_4h


def test_warmup_feed_indicator_bar_updates_htf():
    t = V4LiveTrader(
        coin="TEST",
        omega_low=1.0,
        omega_high=20.0,
        edge_thr=0.002,
        use_kappa_filter=False,
        vol_max=2.0,
        atr_sl=1.5,
        atr_period=14,
        trail_step=0.5,
        max_rr=8.0,
        cooldown=2,
        confirm_bars=1,
        max_hold_bars=80,
        risk_pct=0.05,
        cost_per_side=0.0006,
    )
    t._bar_idx = 0
    bar = Bar(timestamp="1000", open=100.0, high=101.0, low=99.0, close=100.5, volume=10.0)
    V5TradingAgent._warmup_feed_indicator_bar(t, bar)
    assert t._htf._n_3m == 1
