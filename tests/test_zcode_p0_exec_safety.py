"""ZCode 2026-09-17 P0 execution-safety: sync, REDUCE_ONLY, tighter-only, omega, E5/E6."""
from __future__ import annotations

import inspect
from pathlib import Path

import numpy as np
import pytest

from engine.backtest import _effective_signal_omega_high, bt_v4, gen_signals
from engine.live.agent import V5TradingAgent
from engine.live.exec_safety import event_mode_blocks_opens
from engine.live.heartbeat import v5_heartbeat_loop
from engine.trader import Bar, EventType, OpenPosition, Side, V4LiveTrader
from exchange.binance_client import BinanceClient


def _trader(*, max_rr: float = 3.0) -> V4LiveTrader:
    t = V4LiveTrader(
        coin="TEST",
        omega_low=0.7,
        omega_high=6.0,
        edge_thr=0.0,
        use_kappa_filter=False,
        vol_max=9999.0,
        atr_sl=2.0,
        atr_period=14,
        trail_step=0.2,
        max_rr=max_rr,
        cooldown=0,
        confirm_bars=1,
        max_hold_bars=200,
        risk_pct=0.05,
        cost_per_side=0.0,
        stage1_roi=0.5,
        stage2_roi=1.0,
        stage3_roi=99.0,
        kappa_window=480,
    )
    t.live_leverage = 12
    t._cur_atr = 1.0
    t._bar_idx = 10
    return t


def test_both_open_sync_does_not_wipe_state():
    src = inspect.getsource(V5TradingAgent.sync_position_from_exchange)
    assert "if local_has_position and exchange_pos:" in src
    assert "_sync_open_with_exchange" in src
    sync_src = inspect.getsource(V5TradingAgent._sync_open_with_exchange)
    assert "confirm_open_filled" in sync_src
    assert "get_dynamic_stop_limit" not in sync_src
    assert "_ensure_protective_stop" in sync_src


def test_heartbeat_restore_uses_resolve_position_side():
    src = inspect.getsource(v5_heartbeat_loop)
    assert "resolve_position_side" in src
    assert src.count('restore_position_side = "LONG" if current_position_side == "BUY"') == 0


def test_reduce_and_harvest_sl_use_resolve_position_side():
    harvest = inspect.getsource(V5TradingAgent._handle_harvest_reduce)
    reduce = inspect.getsource(V5TradingAgent._handle_reduce)
    assert "_exchange_position_side" in harvest
    assert "_exchange_position_side" in reduce


def test_pre_open_and_worker_read_reduce_only():
    pre = inspect.getsource(V5TradingAgent._pre_open_checks)
    inner = inspect.getsource(V5TradingAgent._pre_open_checks_inner)
    assert "_event_mode_blocks_open" in pre or "_event_mode_blocks_open" in inner
    from engine.live.order_worker import OrderWorker

    gate = inspect.getsource(OrderWorker._should_enqueue)
    assert "event_mode_blocks_opens" in gate
    blocked, why = event_mode_blocks_opens(event_mode="REDUCE_ONLY")
    assert blocked is True
    assert "REDUCE_ONLY" in why
    ok, _ = event_mode_blocks_opens(event_mode="NORMAL")
    assert ok is False


def test_harvest_does_not_loosen_existing_stop():
    t = _trader(max_rr=3.0)
    ep, sd = 100.0, 2.0
    tighter = ep + 3.0 * sd  # 106, tighter than harvest lock 104
    t._position = OpenPosition(
        side=Side.LONG,
        entry_bar=8,
        entry_price=ep,
        entry_price_raw=ep,
        stop_loss=tighter,
        risk_distance=sd,
        best_r=3.2,
        confirmed=True,
        cost_per_side=0.0,
        engine_source="MR",
        remaining_ratio=1.0,
        position_qty=10.0,
    )
    bar = Bar(timestamp="1", open=106.5, high=107.0, low=106.2, close=106.8, volume=1.0)
    evts = t._manage_position(bar)
    harvest = [e for e in evts if e.event == EventType.CLOSE_MAX_RR]
    assert harvest
    assert t._position is not None
    assert abs(t._position.stop_loss - tighter) < 1e-9
    assert abs(harvest[0].stop_loss - tighter) < 1e-9


def test_maybe_tighten_stop_never_loosens():
    t = _trader()
    pos = OpenPosition(
        side=Side.LONG,
        entry_bar=1,
        entry_price=100.0,
        entry_price_raw=100.0,
        stop_loss=106.0,
        risk_distance=2.0,
        best_r=3.0,
        confirmed=True,
    )
    assert t._maybe_tighten_stop(pos, 104.0) is False
    assert pos.stop_loss == 106.0
    assert t._maybe_tighten_stop(pos, 107.0) is True
    assert pos.stop_loss == 107.0
    short = OpenPosition(
        side=Side.SHORT,
        entry_bar=1,
        entry_price=100.0,
        entry_price_raw=100.0,
        stop_loss=94.0,
        risk_distance=2.0,
        best_r=3.0,
        confirmed=True,
    )
    assert t._maybe_tighten_stop(short, 96.0) is False
    assert short.stop_loss == 94.0
    assert t._maybe_tighten_stop(short, 93.0) is True
    assert short.stop_loss == 93.0


def test_backtest_stop_hit_uses_stop_price(tmp_path, monkeypatch):
    src = Path("engine/backtest.py").read_text(encoding="utf-8")
    assert "pr = max(best_r - trail_step, 0.0) if best_r > 0 else -1.0" not in src
    n = 80
    h = np.full(n, 100.2)
    lo = np.full(n, 99.8)
    c = np.full(n, 100.0)
    o = np.full(n, 100.0)
    h[20:] = 100.3
    lo[25] = 90.0
    c[25] = 99.0
    sig_r = np.array([18], dtype=np.int64)
    sig_s = np.array([0], dtype=np.int64)
    pnl = bt_v4(
        h, lo, c, o, sig_r, sig_s,
        2.0, 14, 0.5, 8.0, 0, 1, 40, 0.0,
    )
    assert len(pnl) >= 1
    # Initial SL is -1R; with tiny MFE the old formula booked 0.
    assert pnl[0] < -0.5


def test_gen_signals_900_maps_to_open_max_omega(monkeypatch):
    monkeypatch.setenv("V5_OPEN_MAX_OMEGA", "25")
    assert _effective_signal_omega_high(900.0) == 25.0
    assert _effective_signal_omega_high(6.0) == 6.0
    n = 8
    omega = np.array([1.0, 2.0, 30.0, 4.0, 1.0, 2.0, 3.0, 4.0], dtype=np.float64)
    is_event = np.zeros(n, dtype=np.int64)
    vol = np.full(n, 0.2)
    hm = np.full(n, 100.0)
    lm = np.full(n, 90.0)
    kappa = np.zeros(n)
    close = np.array([90.0, 90.0, 90.0, 90.0, 90.0, 90.0, 90.0, 90.0])
    adx = np.full(n, 30.0)
    pdi = np.full(n, 20.0)
    mdi = np.full(n, 10.0)
    rows, _ = gen_signals(
        omega, is_event, vol, hm, lm, kappa, close, adx, pdi, mdi,
        0.5, 900.0, 0.8, 0.01, False, False, 25.0,
    )
    # omega=30 at idx 2 would pass uncapped 900, but live cap 25 must drop it.
    assert 2 not in set(int(x) for x in rows)


def test_effective_omega_high_default_is_25(monkeypatch):
    monkeypatch.delenv("V5_OPEN_MAX_OMEGA", raising=False)
    t = _trader()
    t.omega_high = 900.0
    assert t._effective_omega_high() == 25.0


def test_on_bar_is_exception_protected():
    src = inspect.getsource(V5TradingAgent._on_kline_impl)
    assert "EXCEPTION_LOG.record(\"main.on_bar\"" in src or "EXCEPTION_LOG.record('main.on_bar'" in src


@pytest.mark.asyncio
async def test_verify_fetch_fail_is_unknown_not_missing():
    c = BinanceClient(api_key="x", api_secret="y")

    async def _boom(_symbol):
        raise RuntimeError("net")

    c.get_open_orders = _boom  # type: ignore[method-assign]
    c.get_open_algo_orders = _boom  # type: ignore[method-assign]
    got = await c._verify_trigger_order_exists(
        symbol="BTCUSDT",
        order_type_match="STOP_MARKET",
        side="SELL",
        position_side="BOTH",
        trigger_price=100.0,
        max_attempts=1,
    )
    assert got is None


@pytest.mark.asyncio
async def test_verify_empty_books_is_missing():
    c = BinanceClient(api_key="x", api_secret="y")

    async def _empty(_symbol):
        return []

    c.get_open_orders = _empty  # type: ignore[method-assign]
    c.get_open_algo_orders = _empty  # type: ignore[method-assign]
    got = await c._verify_trigger_order_exists(
        symbol="BTCUSDT",
        order_type_match="STOP_MARKET",
        side="SELL",
        position_side="BOTH",
        trigger_price=100.0,
        max_attempts=1,
    )
    assert got is False
