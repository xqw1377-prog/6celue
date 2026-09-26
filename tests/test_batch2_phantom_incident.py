"""Batch 2: phantom close reconstruction, incident SM, UNKNOWN PnL win-rate."""
from __future__ import annotations

from dashboard.state import TradeRecord, trade_pnl_known
from engine.live import incident_sm
from engine.live import phantom_close as pc


def test_market_data_exception_is_fail_closed(monkeypatch):
    from engine.orthogonal import runtime as rt
    from engine.trader import V4LiveTrader as T

    monkeypatch.setenv("V5_PORTFOLIO_REGIME_ENFORCE", "1")
    t = T(
        coin="ETH",
        omega_low=1.0,
        omega_high=3.0,
        edge_thr=0.005,
        use_kappa_filter=False,
        vol_max=5.0,
        atr_sl=2.0,
        atr_period=14,
        trail_step=0.3,
        max_rr=3.0,
        cooldown=1,
        confirm_bars=1,
        max_hold_bars=40,
        risk_pct=0.01,
        cost_per_side=0.0004,
    )
    t._bar_ts_advanced = True

    def _boom():
        raise RuntimeError("runtime unavailable")

    monkeypatch.setattr(rt, "last_portfolio_decision", _boom)
    assert t._market_data_blocks_new_signal() is True


def test_reducing_fills_are_close_evidence():
    entry = 1_000.0
    fills = [
        {"side": "BUY", "realizedPnl": "0", "qty": "1", "price": "100", "time": int((entry - 10) * 1000), "orderId": 1},
        {"side": "SELL", "realizedPnl": "-12.5", "qty": "1", "price": "97", "time": int((entry + 30) * 1000), "orderId": 9, "commission": "0.04"},
    ]
    picked = pc.select_close_fills(fills, local_side="LONG", entry_ts=entry, local_qty=1.0, now_ts=entry + 60)
    assert len(picked) == 1
    ev = pc.evidence_from_fills(picked, local_qty=1.0)
    assert ev is not None
    assert ev.pnl_known is True
    assert ev.realized_pnl == -12.5
    assert ev.exit_reason == "CLOSE_STOP"
    assert ev.filled_event_reason == "market_close:EXCHANGE_STOP"


def test_reconstruct_held_when_fill_fetch_fails():
    ev, held = pc.reconstruct(
        fills=None,
        fills_fetch_ok=False,
        income_rows=[],
        symbol="XMRUSDT",
        local_side="SHORT",
        entry_ts=1000.0,
        local_qty=2.0,
        now_ts=2000.0,
    )
    assert held is True
    assert ev is None


def test_reconstruct_falls_back_to_income():
    ev, held = pc.reconstruct(
        fills=[],
        fills_fetch_ok=True,
        income_rows=[{"symbol": "XMRUSDT", "ts": 1100.0, "realized": -28.95, "trade_id": "1"}],
        symbol="XMRUSDT",
        local_side="SHORT",
        entry_ts=1000.0,
        local_qty=2.0,
        now_ts=1200.0,
    )
    assert held is False
    assert ev is not None
    assert ev.pnl_known is True
    assert abs(ev.realized_pnl + 28.95) < 1e-9
    assert ev.source == "EXCHANGE_INCOME"


def test_reconstruct_unknown_pnl_when_no_evidence():
    ev, held = pc.reconstruct(
        fills=[],
        fills_fetch_ok=True,
        income_rows=[],
        symbol="ETHUSDT",
        local_side="LONG",
        entry_ts=1000.0,
        local_qty=1.0,
        now_ts=1200.0,
    )
    assert held is True
    assert ev is None


def test_ack_does_not_block_next_open_intent(tmp_path):
    from engine.live.order_intent import get_store, reset_store

    reset_store()
    store = get_store(tmp_path)
    first = store.create(
        signal_id="EventType.OPEN_LONG",
        client_order_id="V5O_WLD_old",
        symbol="WLDUSDT",
        side="LONG",
    )
    store.update(first.intent_id, status="ACK", order_state="ACK")
    acked = store.get(first.intent_id)
    assert acked is not None
    assert acked.is_valid() is False
    second = store.create(
        signal_id="EventType.OPEN_LONG",
        client_order_id="V5O_ETH_new",
        symbol="ETHUSDT",
        side="LONG",
    )
    assert second.client_order_id == "V5O_ETH_new"
    assert second.symbol == "ETHUSDT"
    reset_store()


def test_incident_blocks_restore(monkeypatch):
    incident_sm.reset_for_tests()
    monkeypatch.setenv("V5_INCIDENT_TTL_S", "90")
    now = 2_000_000.0
    ok, why = incident_sm.authoritative_open_for_restore(
        "WLDUSDT", locally_closed=False, exchange_amt=472.0, now=now
    )
    assert ok is True
    assert why == ""

    blocked, reason = incident_sm.authoritative_open_for_restore(
        "WLDUSDT", locally_closed=True, exchange_amt=472.0, now=now
    )
    assert blocked is False
    assert reason == "LOCAL_CLOSED"

    incident_sm.note_position_unknown("timeout", now=now)
    blocked, reason = incident_sm.authoritative_open_for_restore(
        "WLDUSDT", locally_closed=False, exchange_amt=472.0, now=now
    )
    assert blocked is False
    assert "POSITION_API_UNKNOWN" in reason

    incident_sm.reset_for_tests()
    incident_sm.note_order_unknown("WLDUSDT", "algo timeout", now=now)
    blocked, reason = incident_sm.authoritative_open_for_restore(
        "WLDUSDT", locally_closed=False, exchange_amt=472.0, now=now
    )
    assert blocked is False
    assert "ORDER_API_UNKNOWN" in reason

    incident_sm.reset_for_tests()
    blocked, reason = incident_sm.authoritative_open_for_restore(
        "WLDUSDT", locally_closed=False, exchange_amt=None, now=now
    )
    assert blocked is False
    assert reason == "NO_AUTHORITATIVE_ROW"
    blocked, reason = incident_sm.authoritative_open_for_restore(
        "WLDUSDT", locally_closed=False, exchange_amt=0.0, now=now
    )
    assert blocked is False
    assert reason == "EXCHANGE_FLAT"
    incident_sm.reset_for_tests()


def test_incident_blocks_local_flat(monkeypatch):
    incident_sm.reset_for_tests()
    monkeypatch.setenv("V5_INCIDENT_TTL_S", "90")
    now = 1_000_000.0
    assert incident_sm.may_declare_local_flat("ETHUSDT", now=now)[0] is True
    incident_sm.note_order_unknown("ETHUSDT", "timeout", now=now)
    ok, why = incident_sm.may_declare_local_flat("ETHUSDT", now=now + 1)
    assert ok is False
    assert "ORDER_API_UNKNOWN" in why
    assert incident_sm.may_declare_local_flat("BTCUSDT", now=now + 1)[0] is True
    incident_sm.note_position_unknown("bulk timeout", now=now)
    assert incident_sm.may_declare_local_flat("BTCUSDT", now=now + 1)[0] is False
    incident_sm.reset_for_tests()


def test_unknown_pnl_excluded_from_win_rate():
    known_win = TradeRecord(symbol="ETHUSDT", pnl_usd=1.0, pnl_known=True, quantity=1.0, order_id=1)
    known_loss = TradeRecord(symbol="ETHUSDT", pnl_usd=-2.0, pnl_known=True, quantity=1.0, order_id=2)
    unknown = TradeRecord(symbol="ETHUSDT", pnl_usd=0.0, pnl_known=False, quantity=1.0, order_id=3, invalid_reason="unknown_pnl:phantom_flat")
    sample = [t for t in (known_win, known_loss, unknown) if trade_pnl_known(t)]
    assert unknown not in sample
    assert len(sample) == 2
    wins = sum(1 for t in sample if float(t.pnl_usd) > 0)
    assert wins / len(sample) == 0.5


def test_old_trade_json_defaults_pnl_known_true():
    from dashboard.state import _trade_kwargs

    d = _trade_kwargs({"symbol": "ETHUSDT", "pnl_usd": 1.0, "quantity": 1, "order_id": 9})
    assert d.get("pnl_known") is True
