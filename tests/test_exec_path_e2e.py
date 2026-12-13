"""Execution path after PERMISSION: INTENT before any network.

Golden frozen snapshots:
  TIAUSDT|MR|1787601600000|SHORT|mr-4h-edge-v5
  ENAUSDT|MR|1787587200000|LONG|mr-4h-edge-v5
"""
from __future__ import annotations

import asyncio
import time
from types import SimpleNamespace

import pytest

from engine.live.exec_submit import (
    GOLDEN_ENA_LONG,
    GOLDEN_TIA_SHORT,
    apply_open_leverage,
    classify_pre_rest_fail,
    format_open_rest_error,
    mark_submit_attempt,
    persist_intent_before_network,
    prefer_cached_open_wallet,
    resolve_open_wallet,
    stable_open_client_order_id,
)
from engine.live.confirm_queue import (
    apply_completed_bars,
    bars_elapsed_from_completed,
    restore_into_trader,
    save_items,
    upsert_item,
)
from engine.live import position_caps as caps
from engine.trader import Side, V4LiveTrader


class _Persist:
    def __init__(self):
        self.events = []
        self.network_calls = []

    def __call__(self, **kwargs):
        assert not self.network_calls, "INTENT persisted after network"
        self.events.append(dict(kwargs))


class MockExchange:
    def __init__(self, mode: str):
        self.mode = mode
        self.place_calls = []
        self.network = []
        self.orders = {}
        self.positions = {}

    async def get_usdt_balance(self):
        self.network.append("get_usdt_balance")
        if self.mode == "balance0":
            return 0.0
        if self.mode == "balance_timeout":
            raise TimeoutError("get_usdt_balance")
        return 10000.0

    async def set_leverage(self, symbol, leverage):
        self.network.append("set_leverage")
        if self.mode == "leverage_timeout":
            raise TimeoutError("set_leverage")
        return {"leverage": leverage}

    async def place_market_order(self, symbol, side, quantity, position_side="BOTH", client_order_id=""):
        self.network.append("place_market_order")
        self.place_calls.append(str(client_order_id))
        if self.mode == "reject":
            from exchange.binance_client import OrderResult
            return OrderResult(error="-2010: rejected", client_order_id=client_order_id)
        if self.mode == "ack":
            from exchange.binance_client import OrderResult
            self.orders[client_order_id] = True
            self.positions[symbol] = {"positionAmt": quantity if side == "BUY" else -quantity}
            return OrderResult(
                order_id=11,
                symbol=symbol,
                side=side,
                status="FILLED",
                avg_price=1.0,
                quantity=quantity,
                executed_qty=quantity,
                client_order_id=client_order_id,
            )
        raise AssertionError(f"place should not run in mode={self.mode}")


def test_intent_persists_before_any_network_tia_ena():
    for sid, side in ((GOLDEN_TIA_SHORT, "SHORT"), (GOLDEN_ENA_LONG, "LONG")):
        persist = _Persist()
        exch = MockExchange("ack")
        persist.network_calls = exch.network
        coid = persist_intent_before_network(persist, signal_id=sid, side=side, symbol=sid.split("|")[0])
        assert coid == stable_open_client_order_id(sid)
        evs = [e["event"] for e in persist.events]
        assert evs == ["INTENT_CREATED"]
        assert persist.events[0]["client_order_id"] == coid
        assert exch.network == []
        assert exch.place_calls == []
        mark_submit_attempt(persist, signal_id=sid, side=side, symbol=sid.split("|")[0], client_order_id=coid)
        assert [e["event"] for e in persist.events] == ["INTENT_CREATED", "ORDER_SUBMIT_ATTEMPT"]
        assert persist.events[1]["client_order_id"] == coid
        assert persist.events[1]["reason"] == "pre_place"
        assert exch.network == []


def test_stable_coid_idempotent_across_restart():
    a = stable_open_client_order_id(GOLDEN_TIA_SHORT)
    b = stable_open_client_order_id(GOLDEN_TIA_SHORT)
    c = stable_open_client_order_id(GOLDEN_ENA_LONG)
    assert a == b
    assert a != c
    assert a.startswith("V5O")
    assert len(a) <= 36


def test_balance_unknown_aborts_without_place():
    res = classify_pre_rest_fail(TimeoutError("get_usdt_balance"), kind="balance")
    assert res.status == "FAIL"
    assert res.fail_stage == "BALANCE"
    assert res.opened is False
    assert res.consumed is False
    assert res.reservation_released is True
    assert "BALANCE_UNKNOWN" in res.reason


def test_resolve_open_wallet_cache_only_after_rest_fail():
    live, src = resolve_open_wallet(live=317.9, live_ok=True, cached_wallet=1.0, cache_age_s=1.0)
    assert live == 317.9
    assert src == "rest"
    zero, zsrc = resolve_open_wallet(live=0.0, live_ok=True, cached_wallet=317.9, cache_age_s=1.0)
    assert zero is None
    assert zsrc == "wallet=0"
    cached, csrc = resolve_open_wallet(
        live=None, live_ok=False, cached_wallet=317.9, cache_age_s=12.0, cache_max_age_s=90.0
    )
    assert cached == 317.9
    assert csrc == "cache"
    stale, ssrc = resolve_open_wallet(
        live=None, live_ok=False, cached_wallet=317.9, cache_age_s=120.0, cache_max_age_s=90.0
    )
    assert stale is None
    assert ssrc == "BALANCE_UNKNOWN"


def test_prefer_cached_open_wallet_skips_rest_when_fresh():
    # XRP 09:40: cache age 25.3s with wallet 255.80 — must not burn 3x /balance.
    assert prefer_cached_open_wallet(
        cached_wallet=255.8046, cache_age_s=25.3, prefer_max_age_s=45.0
    )
    assert not prefer_cached_open_wallet(
        cached_wallet=255.8046, cache_age_s=50.0, prefer_max_age_s=45.0
    )
    assert not prefer_cached_open_wallet(cached_wallet=0.0, cache_age_s=1.0)


def test_format_open_rest_error_names_empty_timeout():
    assert format_open_rest_error(TimeoutError()) == "TimeoutError"
    assert "TimeoutError" in format_open_rest_error(TimeoutError("set_leverage"))


def test_set_leverage_fail_aborts_without_place():
    res = classify_pre_rest_fail(TimeoutError(), kind="leverage")
    assert res.fail_stage == "SET_LEVERAGE"
    assert res.reason.startswith("SET_LEVERAGE_FAILED:TimeoutError")
    assert res.opened is False
    assert res.consumed is False
    assert res.reservation_released is True


@pytest.mark.asyncio
async def test_apply_open_leverage_retries_then_aborts():
    calls = {"n": 0}

    async def boom(symbol, leverage):
        calls["n"] += 1
        raise TimeoutError()

    ok, src = await apply_open_leverage(
        boom, symbol="XRPUSDT", target=15, timeout_s=8, retries=3, retry_s=0.0
    )
    assert ok is False
    assert src == "TimeoutError"
    assert calls["n"] == 3


@pytest.mark.asyncio
async def test_apply_open_leverage_second_try_ok():
    calls = {"n": 0}

    async def flaky(symbol, leverage):
        calls["n"] += 1
        if calls["n"] < 2:
            raise TimeoutError()
        return {"leverage": leverage}

    ok, src = await apply_open_leverage(
        flaky, symbol="XRPUSDT", target=15, timeout_s=8, retries=3, retry_s=0.0
    )
    assert ok is True
    assert src == "rest"
    assert calls["n"] == 2


@pytest.mark.asyncio
async def test_apply_open_leverage_cache_match_skips_post():
    calls = {"n": 0}

    async def boom(symbol, leverage):
        calls["n"] += 1
        raise TimeoutError()

    ok, src = await apply_open_leverage(
        boom, symbol="XRPUSDT", target=15, cached_leverage=15, retries=3
    )
    assert ok is True
    assert src == "cache_match"
    assert calls["n"] == 0


@pytest.mark.asyncio
async def test_ack_and_explicit_reject_same_coid():
    sid = GOLDEN_TIA_SHORT
    persist = _Persist()
    coid = persist_intent_before_network(persist, signal_id=sid, side="SHORT", symbol="TIAUSDT")
    ack_ex = MockExchange("ack")
    order = await ack_ex.place_market_order("TIAUSDT", "SELL", 1.0, client_order_id=coid)
    assert order.error is None
    assert ack_ex.place_calls == [coid]

    rej_ex = MockExchange("reject")
    order2 = await rej_ex.place_market_order("TIAUSDT", "SELL", 1.0, client_order_id=coid)
    assert order2.error
    assert rej_ex.place_calls == [coid]


@pytest.mark.asyncio
async def test_balance_zero_never_places():
    exch = MockExchange("balance0")
    persist = _Persist()
    persist.network_calls = []
    coid = persist_intent_before_network(persist, signal_id=GOLDEN_ENA_LONG, side="LONG", symbol="ENAUSDT")
    persist.network_calls = exch.network
    bal = await exch.get_usdt_balance()
    assert bal == 0.0
    assert "place_market_order" not in exch.network
    assert coid == stable_open_client_order_id(GOLDEN_ENA_LONG)


def test_positions_unknown_blocks_acquire_empty_book_not_flat():
    caps._RESERVATIONS.clear()
    caps._CLOSING.clear()
    caps.mark_positions_unknown("test_timeout")
    sw = SimpleNamespace(_state=SimpleNamespace(exchange_positions={}, agents={}))
    sw._live_agents = {}
    assert caps.positions_book_unknown(sw) is True
    ok, reason, total, same = asyncio.run(caps.acquire_open_permit(sw, symbol="TIAUSDT", side="SHORT"))
    assert ok is False
    assert reason == "POSITIONS_UNKNOWN"
    assert "TIAUSDT" not in caps._RESERVATIONS
    caps.mark_positions_authoritative(sw)
    assert caps.positions_book_unknown(sw) is False
    assert caps.count_open(sw) == 0


def test_authoritative_empty_book_is_flat_not_unknown():
    caps._RESERVATIONS.clear()
    caps._CLOSING.clear()
    sw = SimpleNamespace(_state=SimpleNamespace(exchange_positions={}, agents={}))
    sw._live_agents = {}
    caps.mark_positions_authoritative(sw)
    assert caps.count_open(sw) == 0
    ok, reason, *_ = asyncio.run(caps.acquire_open_permit(sw, symbol="ENAUSDT", side="LONG"))
    assert ok is True
    assert reason == "OK"
    caps.release_open_slot("ENAUSDT")


def test_try_open_fail_is_explicit_not_opened(monkeypatch):
    monkeypatch.setenv("V5_STRATEGY_PARITY_MODE", "1")
    t = V4LiveTrader(
        coin="TIA",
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
    from engine.trader import Bar
    bar = Bar(timestamp="1700000000000", open=1.0, high=1.1, low=0.9, close=1.0, volume=1.0)
    t._pending_signal_side = None
    evt = t._try_open(bar)
    assert evt is None
    assert t._last_try_open_stage == "NO_SIDE"
    assert t._position is None


FIXED_NOW = 1_787_610_000.0


def test_confirm_queue_restore_does_not_reset_timer(tmp_path, monkeypatch):
    import engine.live.confirm_queue as cq

    monkeypatch.setattr(cq.time, "time", lambda: FIXED_NOW)
    sid = GOLDEN_TIA_SHORT
    created_bar = 1_787_601_600_000
    # Within the 30-minute candidate lifetime on a fixed clock.
    created_at = FIXED_NOW - 600.0
    item = {
        "signal_id": sid,
        "symbol": "TIAUSDT",
        "side": "SHORT",
        "origin_engine": "MR",
        "created_at": created_at,
        "created_bar_ts": created_bar,
        "required_confirm_bars": 4,
        "confirmed_bars": 2,
        "expires_at": FIXED_NOW + 86_400.0,
        "portfolio_snapshot_version": "portfolio-regime-20260823|RANGE|MR",
        "status": "WAITING",
    }
    upsert_item(item, tmp_path)
    last = created_bar + 3 * 180_000
    advanced = apply_completed_bars(item, last)
    assert advanced["confirmed_bars"] == 3
    assert advanced["created_at"] == created_at
    assert bars_elapsed_from_completed(created_bar, last) == 3

    t = V4LiveTrader(
        coin="TIA",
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
        confirm_bars=4,
        max_hold_bars=80,
        risk_pct=0.05,
        cost_per_side=0.0006,
    )
    t._bar_idx = 20
    restored = restore_into_trader(t, symbol="TIAUSDT", last_completed_bar_ts_ms=last, state_dir=tmp_path)
    assert restored is not None
    assert t._pending_signal_id == sid
    assert t._pending_created_at == created_at
    assert t._pending_stage in {"WAITING", "CONFIRMED"}
    assert int(t._bar_idx) - int(t._pending_signal_bar) >= 2


def test_confirm_queue_restore_expires_overage_waiting(tmp_path, monkeypatch):
    import engine.live.confirm_queue as cq

    monkeypatch.setattr(cq.time, "time", lambda: FIXED_NOW)
    item = {
        "signal_id": GOLDEN_TIA_SHORT,
        "symbol": "TIAUSDT",
        "side": "SHORT",
        "origin_engine": "MR",
        "created_at": FIXED_NOW - 3_600.0,
        "created_bar_ts": 1_787_601_600_000,
        "required_confirm_bars": 4,
        "confirmed_bars": 3,
        "expires_at": FIXED_NOW + 86_400.0,
        "portfolio_snapshot_version": "portfolio-regime-20260823|RANGE|MR",
        "status": "WAITING",
    }
    upsert_item(item, tmp_path)
    t = V4LiveTrader(
        coin="TIA", omega_low=1.0, omega_high=20.0, edge_thr=0.002, use_kappa_filter=False,
        vol_max=2.0, atr_sl=1.5, atr_period=14, trail_step=0.5, max_rr=8.0, cooldown=2,
        confirm_bars=4, max_hold_bars=80, risk_pct=0.05, cost_per_side=0.0006,
    )
    t._bar_idx = 20
    last = 1_787_601_600_000 + 3 * 180_000
    assert restore_into_trader(t, symbol="TIAUSDT", last_completed_bar_ts_ms=last, state_dir=tmp_path) is None
    from engine.live.confirm_queue import load_items

    [row] = [i for i in load_items(tmp_path) if i["signal_id"] == GOLDEN_TIA_SHORT]
    assert row["status"] == "EXPIRED"
    assert "SIGNAL_MAX_AGE" in row["consume_reason"]


def test_no_new_signal_id_when_bar_ts_not_advancing(monkeypatch):
    monkeypatch.setenv("V5_STRATEGY_PARITY_MODE", "1")
    monkeypatch.delenv("V5_PORTFOLIO_REGIME_ENFORCE", raising=False)
    t = V4LiveTrader(
        coin="TIA",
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
        confirm_bars=4,
        max_hold_bars=80,
        risk_pct=0.05,
        cost_per_side=0.0006,
    )
    from engine.trader import Bar
    t._mr_open_permitted = lambda: True  # type: ignore[method-assign]
    t._check_signal = lambda bar: Side.LONG  # type: ignore[method-assign]
    t._try_open = lambda bar, side=None: None  # type: ignore[method-assign]
    bar0 = Bar(timestamp="1787601600000", open=1, high=1, low=1, close=1, volume=1)
    t.on_bar(bar0)
    sid = t._pending_signal_id
    assert sid
    t._pending_signal_bar = -1
    t._pending_signal_id = ""
    t._pending_stage = ""
    t.on_bar(bar0)
    assert t._pending_signal_id == ""
    assert t._bar_ts_advanced is False


def test_choose_ref_symbol_is_btc_never_aave(tmp_path, monkeypatch):
    from engine.regime_trace import choose_ref_symbol, regime_enforce_should_block, write_regime_live_snapshot
    act = ["AAVEUSDT", "ENAUSDT", "TIAUSDT"]
    assert choose_ref_symbol(act, "ETHUSDT") == "BTCUSDT"
    assert choose_ref_symbol([], "") == "BTCUSDT"
    monkeypatch.setenv("V5_REGIME_CONSERVATIVE_ENFORCE", "1")
    write_regime_live_snapshot(tmp_path, {
        "conservative_recommended": True,
        "ref_symbol": "AAVEUSDT",
        "ts": time.time(),
        "inputs_hash": "x" * 32,
    })
    block, _reason = regime_enforce_should_block(state_dir=tmp_path)
    assert block is False
