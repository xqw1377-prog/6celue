"""Follow-up exec safety: E4/E7/E11/E13, tighter-only, unknown position mode."""
from __future__ import annotations

import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from engine.live.fact_snapshot import snapshot_is_fresh
from engine.live.orphan_stops import should_cancel_orphan_protective
from engine.live.position_caps import (
    _HOLD_FOREVER,
    _RESERVATIONS,
    hold_open_slot,
    release_open_slot,
)
from engine.trader import OpenPosition, Side, V4LiveTrader
from exchange.binance_client import BinanceClient, PositionModeUnknown


def _trader() -> V4LiveTrader:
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
        max_rr=3.0,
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


def test_e4_delayed_snapshot_does_not_cancel():
    now = 1_000_000.0
    ok, why = should_cancel_orphan_protective(
        book_authoritative=True,
        exchange_qty=0.0,
        last_stop_placed_ts=now - 5.0,
        now=now,
        grace_s=180.0,
    )
    assert ok is False
    assert why == "RECENT_STOP_GRACE"


def test_e4_query_unknown_does_not_cancel():
    ok, why = should_cancel_orphan_protective(
        book_authoritative=True,
        exchange_qty=None,
        now=1.0,
    )
    assert ok is False
    assert why == "POSITION_QUERY_UNKNOWN"


def test_e4_local_open_or_inflight_does_not_cancel():
    ok, why = should_cancel_orphan_protective(
        book_authoritative=True,
        exchange_qty=0.0,
        local_position_open=True,
        now=1.0,
    )
    assert ok is False and why == "LOCAL_POSITION_OPEN"
    ok, why = should_cancel_orphan_protective(
        book_authoritative=True,
        exchange_qty=0.0,
        inflight_open=True,
        now=1.0,
    )
    assert ok is False and why == "INFLIGHT_OPEN"


def test_e4_stale_book_does_not_cancel():
    ok, why = should_cancel_orphan_protective(
        book_authoritative=False,
        exchange_qty=0.0,
        now=1.0,
    )
    assert ok is False
    assert why == "BOOK_NOT_AUTHORITATIVE"


def test_e4_confirmed_flat_cancels():
    ok, why = should_cancel_orphan_protective(
        book_authoritative=True,
        exchange_qty=0.0,
        now=1_000_000.0,
        last_open_fill_ts=1.0,
        last_stop_placed_ts=1.0,
        grace_s=180.0,
    )
    assert ok is True
    assert why == "FLAT_CONFIRMED"


def test_e13_ttl_does_not_drop_held_reservation(monkeypatch):
    from engine.live import position_caps as caps

    _RESERVATIONS.clear()
    hold_open_slot("AAAUSDT", "LONG")
    assert _RESERVATIONS["AAAUSDT"][1] == _HOLD_FOREVER
    caps._purge_stale_reservations(now=time.time() + 10_000)
    assert "AAAUSDT" in _RESERVATIONS
    release_open_slot("AAAUSDT")


def test_e13_submitted_intent_keeps_expired_ttl(tmp_path, monkeypatch):
    from engine.live import position_caps as caps
    from engine.live.order_intent import get_store, reset_store

    reset_store()
    store = get_store(state_dir=tmp_path)
    it = store.create(
        signal_id="AAAUSDT|MR|1|LONG|x",
        client_order_id="c1",
        symbol="AAAUSDT",
        side="LONG",
        ttl_s=1.0,
    )
    store.mark_submit_attempt(it.intent_id)
    assert _RESERVATIONS["AAAUSDT"][1] == _HOLD_FOREVER
    caps._purge_stale_reservations(now=time.time() + 10_000)
    assert "AAAUSDT" in _RESERVATIONS
    release_open_slot("AAAUSDT")
    reset_store()


def test_reduce_50_does_not_loosen_to_break_even():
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
    assert t._maybe_tighten_stop(pos, 100.0) is False
    assert pos.stop_loss == 106.0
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
    assert t._maybe_tighten_stop(short, 100.0) is False
    assert short.stop_loss == 94.0


def test_e7_parity_gap_parse_failure_is_unknown(tmp_path, monkeypatch):
    monkeypatch.setenv("V5_KILL_SWITCH_ENABLE", "1")
    monkeypatch.setenv("V5_RISK_FAIL_CLOSED", "1")
    import engine.live.risk_guards as rg

    rg._KILL = None
    rg._KILL_DIR = ""
    (tmp_path / "wallet_day_ledger.json").write_text("{not json", encoding="utf-8")
    status, gap = rg._parity_gap_pct(tmp_path)
    assert status == "UNKNOWN"
    assert gap == 0.0
    sw = SimpleNamespace(_state=SimpleNamespace(balance=SimpleNamespace(total_balance=100, unrealized_pnl=0)))
    sw._dir = str(tmp_path)
    blocked, reason = rg.kill_switch_blocks_opens(state_writer=sw, state_dir=tmp_path)
    assert blocked is True
    assert "PARITY_GAP_UNKNOWN" in reason


def test_e7_parity_gap_accepts_current_wallet_ledger_schema(tmp_path):
    import engine.live.risk_guards as rg

    (tmp_path / "wallet_day_ledger.json").write_text(
        '{"wallet":{"wallet0":300.0,"wallet_delta":-0.5},'
        '"recon":{"residual_wallet_minus_income":0.0,"aligned":true},'
        '"local_trades_by_type":{},"strategy_local_pnl":0.0}',
        encoding="utf-8",
    )
    status, gap = rg._parity_gap_pct(tmp_path)
    assert status == "OK"
    assert gap == 0.0


def test_e11_stale_snapshot_is_not_permission():
    snap = SimpleNamespace(ts=time.time() - 3600, version=1)
    ok, why = snapshot_is_fresh(snap, ttl_s=180.0)
    assert ok is False
    assert "SNAPSHOT_STALE" in why
    missing = SimpleNamespace(ts=0.0, version=0)
    ok, why = snapshot_is_fresh(missing, ttl_s=180.0)
    assert ok is False
    assert why == "SNAPSHOT_TS_MISSING"
    fresh = SimpleNamespace(ts=time.time(), version=3)
    ok, why = snapshot_is_fresh(fresh, ttl_s=180.0, expected_version=3)
    assert ok is True
    ok, why = snapshot_is_fresh(fresh, ttl_s=180.0, expected_version=9)
    assert ok is False
    assert "VERSION_MISMATCH" in why


def test_unknown_mode_does_not_guess_both():
    c = BinanceClient(api_key="x", api_secret="y")
    with pytest.raises(PositionModeUnknown):
        c.resolve_position_side("LONG")
    assert c.try_resolve_position_side("SHORT") is None
    c._hedge_mode = True
    assert c.resolve_position_side("LONG") == "LONG"
    c._hedge_mode = False
    assert c.resolve_position_side("LONG") == "BOTH"


def test_e6_recover_does_not_replay_events():
    from engine.live.agent import V5TradingAgent

    src = Path("engine/live/agent.py").read_text(encoding="utf-8")
    assert "_recover_after_on_bar_exception" in src
    assert "await self._recover_after_on_bar_exception(bar)" in src
    body = V5TradingAgent._recover_after_on_bar_exception.__doc__ or ""
    assert "exit duty" in body.lower()
    recover_src = src.split("async def _recover_after_on_bar_exception", 1)[1].split("\n    async def ", 1)[0]
    assert "self.trader.on_bar(" not in recover_src
    assert "_manage_position" in recover_src
