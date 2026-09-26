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


def test_htf_ready_after_1500_warmup_bars():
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
    assert snap.ready is True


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
