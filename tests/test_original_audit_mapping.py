"""Original Devin 1–10 items must stay unmerged.

confirm_bars / SL-R / HWM / REDUCE_ONLY are not substitutes for:
scope bug, same-bar fill, account risk budget, worker final gates, E13 persist-before-network.
"""
from __future__ import annotations

import inspect
import json
import logging
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

from engine.backtest import signal_to_entry_bar
from engine.live.exec_safety import (
    event_mode_blocks_opens,
    final_open_gate_blocks,
    intent_binding_blocks,
    intent_freshness_blocks,
    intent_stale_blocks,
    new_opens_disabled,
    position_book_blocks,
    protection_capacity_blocks,
    current_permission_blocks,
)
from engine.live.exec_submit import stable_open_client_order_id
from engine.live.mr_cluster import evaluate_mr_cluster, reset_for_tests as reset_cluster
from engine.live.order_intent import get_store, reset_store, snapshot_trade_event
from engine.live.position_caps import (
    _RESERVATION_RISK,
    _RESERVATIONS,
    hold_open_slot,
    release_open_slot,
    reservation_risk_usd,
    restore_liability_reservations,
)
from engine.live.protection_slots import (
    is_protection_restore_pending,
    mark_protection_restore_pending,
    reset_for_tests as reset_protect,
)
from engine.live.sizing_gate import resolve_open_sizing
from engine.trader import Bar, EventType, OpenPosition, Side, V4LiveTrader, check_alpha_override


def _trader(**kwargs) -> V4LiveTrader:
    kw = dict(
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
        kappa_window=480,
    )
    kw.update(kwargs)
    t = V4LiveTrader(**kw)
    t.live_leverage = 12
    t._cur_atr = 1.0
    t._cur_omega = 2.0
    t._cur_vol_ratio = 0.5
    t._cur_h_max_4h = 100.0
    t._cur_l_min_4h = 90.0
    t._cur_is_event = False
    t._bar_idx = 50
    t._last_exit_bar = -999
    t._last_flatten_ts = 0.0
    t._force_flatten_pending = False
    t._router_enforce_override = False
    return t


def _bar(i: int, *, open_: float, high: float, low: float, close: float) -> Bar:
    return Bar(
        timestamp=str(1_700_000_000_000 + i * 180_000),
        open=open_,
        high=high,
        low=low,
        close=close,
        volume=1.0,
    )


def test_alpha_override_import_is_module_level():
    src = inspect.getsource(V4LiveTrader._check_signal)
    assert "import check_alpha_override" not in src
    assert "from engine.alpha_override import" not in src
    assert check_alpha_override is not None


def test_alpha_override_long_and_short_paths_no_unbound(monkeypatch):
    calls = []

    def _override(symbol, direction, edge, risk, **kwargs):
        calls.append(str(direction).upper())
        return {
            "allowed": True,
            "triggered": True,
            "adjusted_edge": 0.0,
            "adjusted_risk": 0.03,
            "reason": f"test-{direction}",
        }

    monkeypatch.setattr("engine.trader.check_alpha_override", _override)
    t = _trader()
    short_bar = _bar(0, open_=99.0, high=101.0, low=98.0, close=100.0)
    assert t._check_signal(short_bar) == Side.SHORT
    assert "SHORT" in calls
    assert t._alpha_override_adjusted is not None
    evt_s = t._try_open(short_bar, Side.SHORT)
    assert evt_s is not None
    assert evt_s.event == EventType.OPEN_SHORT
    t.abort_open()

    t = _trader()
    monkeypatch.setattr("engine.trader.check_alpha_override", _override)
    long_bar = _bar(1, open_=91.0, high=92.0, low=89.0, close=90.0)
    assert t._check_signal(long_bar) == Side.LONG
    assert "LONG" in calls
    assert t._alpha_override_adjusted is not None
    evt_l = t._try_open(long_bar, Side.LONG)
    assert evt_l is not None
    assert evt_l.event == EventType.OPEN_LONG


def test_decision_bar_is_not_fill_bar(monkeypatch):
    monkeypatch.setenv("V5_STRATEGY_PARITY_MODE", "1")
    assert signal_to_entry_bar(10, 0) == 11
    assert signal_to_entry_bar(10, 1) == 11
    t = _trader(confirm_bars=1)
    t._bar_idx = -1
    t._mr_open_permitted = lambda: True  # type: ignore[method-assign]
    t._check_signal = lambda bar: Side.LONG  # type: ignore[method-assign]
    fills: list[tuple[int, float, float]] = []

    def _capture_open(bar, side=None):
        fills.append((int(t._bar_idx), float(bar.open), float(bar.close)))
        return None

    t._try_open = _capture_open  # type: ignore[method-assign]
    signal = _bar(0, open_=100.0, high=101.0, low=99.0, close=100.5)
    fill = _bar(1, open_=110.0, high=111.0, low=109.0, close=110.2)
    e0 = t.on_bar(signal)
    assert all(getattr(e, "event", None) not in {EventType.OPEN_LONG, EventType.OPEN_SHORT} for e in e0)
    assert t._pending_signal_bar == 0
    assert fills == []
    t.on_bar(fill)
    assert t._pending_stage == "EXPIRED"
    assert t._last_open_block_reason == "TryOpenFailed"
    assert fills, "fill must happen on the bar after the close decision"
    bar_idx, entry_open, _close = fills[0]
    assert bar_idx == 1
    assert abs(entry_open - 110.0) < 1e-9
    assert abs(entry_open - 100.5) > 1.0


def test_account_risk_qty_from_stop_distance():
    evt = SimpleNamespace(engine_source="MR", target_quantity=0.0, target_notional_usd=0.0, position_risk_pct=0.05)
    d = resolve_open_sizing(
        evt,
        entry_price=100.0,
        stop_distance=2.0,
        balance=1000.0,
        capital_notional=None,
        capital_error="",
        capital_enforce=False,
    )
    assert d.ok is True
    assert abs(d.quantity - 25.0) < 1e-9
    assert abs(d.quantity * 2.0 - 50.0) < 1e-9


def test_concurrent_reservation_occupies_cluster_budget():
    reset_cluster()
    _RESERVATIONS.clear()
    _RESERVATION_RISK.clear()
    hold_open_slot("AAAUSDT", "SHORT", risk_usd=80.0)
    hold_open_slot("BBBUSDT", "SHORT", risk_usd=80.0)
    ok, why = evaluate_mr_cluster(
        symbol="CCCUSDT",
        side="SHORT",
        engine="MR",
        new_stop_risk=40.0,
        state_writer=None,
        wallet=200.0,
    )
    assert ok is False
    assert "MrClusterStopBudget" in why
    release_open_slot("AAAUSDT")
    release_open_slot("BBBUSDT")
    reset_cluster()


def test_worker_final_gate_quota_ttl_freshness_binding(tmp_path):
    from engine.live import protection_slots

    protection_slots.reset_for_tests()
    protection_slots.mark_exchange_algo_count(0)
    reset_store()
    store = get_store(tmp_path)
    sid = "ENAUSDT|MR|1|LONG|mr-4h-edge-v5"
    coid = stable_open_client_order_id(sid)
    now = time.time()
    it = store.create(
        signal_id=sid,
        client_order_id=coid,
        symbol="ENAUSDT",
        side="LONG",
        quantity=10.0,
        evt_snapshot={"entry_price": 1.0, "stop_loss": 0.9, "quantity": 10.0, "ts": now},
        emit_event=False,
    )
    blocked, why = final_open_gate_blocks(it, state_writer=None, now=now)
    assert blocked is False, why

    it.expires_at = now - 10
    blocked, why = intent_stale_blocks(it, now=now)
    assert blocked is True and why == "INTENT_EXPIRED"
    it.expires_at = now + 600

    it.evt_snapshot = {"ts": now - 10_000, "entry_price": 1.0, "stop_loss": 0.9}
    blocked, why = intent_freshness_blocks(it, now=now)
    assert blocked is True
    assert "STALE" in why or "SNAPSHOT" in why
    it.evt_snapshot = {"ts": now, "entry_price": 1.0, "stop_loss": 0.9}

    it.client_order_id = "not-bound"
    blocked, why = intent_binding_blocks(it)
    assert blocked is True and why == "COID_SIGNAL_MISMATCH"
    it.client_order_id = coid
    assert intent_binding_blocks(it) == (False, "")

    sw = SimpleNamespace(_state=SimpleNamespace(
        exchange_positions={
            f"S{i}USDT": SimpleNamespace(quantity=1.0, side="LONG") for i in range(8)
        },
        positions_book_status="AUTHORITATIVE",
        positions_book_ts=now,
    ))
    from engine.live import position_caps as caps

    caps._BOOK_STATUS = caps.STATUS_AUTHORITATIVE
    blocked, why = final_open_gate_blocks(it, state_writer=sw, now=now)
    assert blocked is True
    assert why.startswith("QUOTA_")
    reset_store()
    _RESERVATIONS.clear()
    _RESERVATION_RISK.clear()
    protection_slots.reset_for_tests()


def test_worker_final_gate_rechecks_positions_protection_and_regime(monkeypatch):
    from engine.live import protection_slots

    now = time.time()
    sw = SimpleNamespace(_state=SimpleNamespace(
        positions_book_status="AUTHORITATIVE",
        positions_book_ts=now - 1000,
    ))
    assert position_book_blocks(state_writer=sw, now=now) == (True, "POSITIONS_STALE")

    protection_slots.reset_for_tests()
    blocked, why = protection_capacity_blocks(SimpleNamespace(symbol="ENAUSDT"))
    assert blocked is True
    assert "UNKNOWN" in why

    protection_slots.mark_exchange_algo_count(0)
    intent = SimpleNamespace(
        symbol="ENAUSDT",
        side="LONG",
        origin_engine="MR",
        evt_snapshot={},
        permission_snapshot_version="v1",
    )
    agent = SimpleNamespace(trader=SimpleNamespace(_mr_open_permitted=lambda: False))
    assert current_permission_blocks(intent, agent=agent) == (True, "CURRENT_REGIME_DENIES_MR")
    protection_slots.reset_for_tests()


def test_worker_final_gate_allows_version_churn_if_still_permitted(monkeypatch):
    from engine.orthogonal import live_gate, runtime

    intent = SimpleNamespace(
        symbol="ENAUSDT",
        side="LONG",
        origin_engine="TREND",
        evt_snapshot={},
        permission_snapshot_version="old",
    )
    current = SimpleNamespace(state_snapshot_version="new")
    monkeypatch.setattr(runtime, "last_permission", lambda symbol: current)
    monkeypatch.setattr(live_gate, "evaluate_new_open", lambda *args, **kwargs: (True, "OK"))

    assert current_permission_blocks(intent) == (False, "")


def test_worker_final_gate_still_denies_when_permission_fails(monkeypatch):
    from engine.orthogonal import live_gate, runtime

    intent = SimpleNamespace(
        symbol="ENAUSDT",
        side="LONG",
        origin_engine="TREND",
        evt_snapshot={},
        permission_snapshot_version="old",
    )
    current = SimpleNamespace(state_snapshot_version="new")
    monkeypatch.setattr(runtime, "last_permission", lambda symbol: current)
    monkeypatch.setattr(
        live_gate, "evaluate_new_open", lambda *args, **kwargs: (False, "Orthogonal_ENTRY_GATE")
    )

    assert current_permission_blocks(intent) == (
        True,
        "CURRENT_PERMISSION_DENIED:Orthogonal_ENTRY_GATE",
    )


def test_e13_persist_reservation_before_network(tmp_path):
    reset_store()
    _RESERVATIONS.clear()
    _RESERVATION_RISK.clear()
    store = get_store(tmp_path)
    sid = "TIAUSDT|MR|1|SHORT|mr-4h-edge-v5"
    coid = stable_open_client_order_id(sid)
    it = store.create(
        signal_id=sid,
        client_order_id=coid,
        symbol="TIAUSDT",
        side="SHORT",
        quantity=20.0,
        evt_snapshot={"entry_price": 1.0, "stop_loss": 1.1, "quantity": 20.0, "ts": time.time()},
        emit_event=False,
    )
    network: list[str] = []

    def place():
        raw = json.loads(Path(store.path()).read_text(encoding="utf-8"))
        rows = raw.get("intents") or []
        row = next(r for r in rows if r.get("client_order_id") == coid)
        assert row["status"] == "SUBMITTING"
        assert float(row.get("risk_usd") or 0.0) == pytest.approx(2.0)
        assert "TIAUSDT" in _RESERVATIONS
        assert reservation_risk_usd("TIAUSDT") == pytest.approx(2.0)
        network.append("place")

    store.mark_submit_attempt(it.intent_id, emit_event=False)
    place()
    assert network == ["place"]

    _RESERVATIONS.clear()
    _RESERVATION_RISK.clear()
    reset_store()
    reloaded = get_store(tmp_path)
    n = restore_liability_reservations(reloaded.all())
    assert n >= 1
    assert "TIAUSDT" in _RESERVATIONS
    assert reservation_risk_usd("TIAUSDT") == pytest.approx(2.0)
    reset_store()
    _RESERVATIONS.clear()
    _RESERVATION_RISK.clear()


def test_unknown_mode_skip_is_not_success():
    reset_protect()
    rec = mark_protection_restore_pending("AAAUSDT", reason="POSITION_MODE_UNKNOWN")
    assert rec["status"] == "RESTORE_PENDING"
    assert is_protection_restore_pending("AAAUSDT") is True
    from engine.live.agent import V5TradingAgent

    src = inspect.getsource(V5TradingAgent._ensure_protective_stop)
    assert "_note_protective_skip" in src
    assert "PROTECTION_RESTORE_PENDING" in inspect.getsource(V5TradingAgent._note_protective_skip)
    reset_protect()


def test_on_bar_exception_keeps_exit_duty():
    t = _trader()
    t._position = OpenPosition(
        side=Side.LONG,
        entry_bar=1,
        entry_price=100.0,
        entry_price_raw=100.0,
        stop_loss=98.0,
        risk_distance=2.0,
        confirmed=True,
        position_qty=1.0,
    )
    hits: list[int] = []
    orig = t._manage_position

    def boom(bar):
        hits.append(int(t._bar_idx))
        if len(hits) == 1:
            raise RuntimeError("manage boom")
        return orig(bar)

    t._manage_position = boom  # type: ignore[method-assign]
    bar0 = _bar(0, open_=100.0, high=101.0, low=99.0, close=100.0)
    with pytest.raises(RuntimeError):
        t.on_bar(bar0)
    assert t._position is not None
    bar1 = _bar(1, open_=99.5, high=100.0, low=97.0, close=97.5)
    events = t.on_bar(bar1)
    assert len(hits) >= 2
    assert t._position is None or any(
        getattr(e, "event", None) in {EventType.CLOSE_STOP, EventType.CLOSE_LOGIC_KILL, EventType.CLOSE_TRAIL}
        or str(getattr(getattr(e, "event", None), "name", "")).startswith("CLOSE")
        for e in events
    )


def test_disable_new_opens_blocks_worker(monkeypatch):
    monkeypatch.setenv("DISABLE_NEW_OPENS", "1")
    blocked, why = event_mode_blocks_opens(event_mode="NORMAL")
    assert blocked is True
    assert why == "DISABLE_NEW_OPENS"
    monkeypatch.delenv("DISABLE_NEW_OPENS", raising=False)
    monkeypatch.setenv("V5_RESTRICTED_PATCH_LOAD", "1")
    assert new_opens_disabled() is True
    blocked, why = event_mode_blocks_opens(event_mode="NORMAL")
    assert blocked is True
    assert why == "DISABLE_NEW_OPENS"
