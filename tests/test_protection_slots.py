"""Protection slot reservation and UNPROTECTED incident rules."""

import asyncio

from engine.live import protection_slots as slots


def setup_function() -> None:
    slots.reset_for_tests()


def test_fail_closed_when_algo_book_unknown():
    ok, reason = slots.can_reserve_protection("ETHUSDT")
    assert ok is False
    assert reason == slots.STATUS_UNKNOWN


def test_reserve_then_exhaust(monkeypatch):
    monkeypatch.setenv("V5_MAX_ALGO_STOPS", "2")
    slots.mark_exchange_algo_count(1)
    ok, reason = slots.reserve_protection_slot("ETHUSDT", ttl_s=60)
    assert ok is True
    assert reason == "OK"
    ok2, reason2 = slots.can_reserve_protection("SOLUSDT")
    assert ok2 is False
    assert "STOP_CAPACITY_EXHAUSTED" in reason2
    assert "-4045" in reason2
    slots.release_protection_slot("ETHUSDT")
    ok3, _ = slots.can_reserve_protection("SOLUSDT")
    assert ok3 is True


def test_same_symbol_rereserve_does_not_double_count(monkeypatch):
    monkeypatch.setenv("V5_MAX_ALGO_STOPS", "1")
    slots.mark_exchange_algo_count(0)
    assert slots.reserve_protection_slot("ETHUSDT")[0] is True
    assert slots.reserve_protection_slot("ETHUSDT")[0] is True
    assert slots.reserved_count() == 1


def test_stale_count_is_unknown(monkeypatch):
    monkeypatch.setenv("V5_ALGO_COUNT_STALE_S", "10")
    slots.mark_exchange_algo_count(0, now=100.0)
    assert slots.algo_book_unknown(now=100.0) is False
    assert slots.algo_book_unknown(now=120.0) is True


def test_preopen_algo_refresh_timeout_preserves_fresh_cache():
    class SlowClient:
        async def get_open_algo_orders(self):
            await asyncio.sleep(1.0)
            return []

    slots.mark_exchange_algo_count(2)
    ok, reason = asyncio.run(
        slots.refresh_exchange_algo_count(SlowClient(), timeout_s=0.01)
    )
    assert ok is False
    assert reason == "timeout>0.1s"
    assert slots.exchange_algo_count() == 2
    assert slots.can_reserve_protection("ETHUSDT")[0] is True


def test_preopen_algo_refresh_updates_count():
    class FastClient:
        async def get_open_algo_orders(self):
            return [{"symbol": "BTCUSDT"}, {"symbol": "ETHUSDT"}]

    ok, reason = asyncio.run(slots.refresh_exchange_algo_count(FastClient()))
    assert ok is True
    assert reason == "OK"
    assert slots.exchange_algo_count() == 2


def test_unprotected_latch_clears_when_exchange_flat():
    slots.mark_exchange_algo_count(0)
    slots.mark_unprotected("BNBUSDT", reason="StopLossPlacementFailed:-4045")
    blocked, why = slots.blocks_new_cluster_risk()
    assert blocked is True
    assert "BNBUSDT" in why
    cleared = slots.reconcile_unprotected_flats([])
    assert cleared == ["BNBUSDT"]
    blocked2, _ = slots.blocks_new_cluster_risk()
    assert blocked2 is False
    slots.mark_unprotected("SUIUSDT", reason="deadline")
    assert slots.reconcile_unprotected_flats({"SUIUSDT"}) == []
    assert slots.is_unprotected("SUIUSDT")
    slots.mark_unprotected("ADAUSDT", reason="unknown-book")
    assert slots.reconcile_unprotected_flats([], positions_known=False) == []
    assert slots.is_unprotected("ADAUSDT")


def test_unprotected_blocks_new_cluster_and_flatten():
    slots.mark_exchange_algo_count(0)
    rec = slots.mark_unprotected("XMRUSDT", reason="StopLossPlacementFailed:-4045", fill_ts=10.0)
    assert rec["symbol"] == "XMRUSDT"
    assert slots.is_unprotected("XMRUSDT")
    blocked, why = slots.blocks_new_cluster_risk()
    assert blocked is True
    assert "XMRUSDT" in why
    flatten, reason = slots.should_flatten_unprotected(
        symbol="XMRUSDT",
        position_open=True,
        has_protective=False,
        fill_ts=10.0,
        now=100.0,
    )
    assert flatten is True
    assert reason == "UNPROTECTED_ACTIVE"
    keep, _ = slots.should_flatten_unprotected(
        symbol="XMRUSDT",
        position_open=True,
        has_protective=True,
        fill_ts=10.0,
        now=100.0,
    )
    assert keep is False


def test_deadline_without_mark(monkeypatch):
    monkeypatch.setenv("V5_PROTECTION_DEADLINE_S", "15")
    flatten, reason = slots.should_flatten_unprotected(
        symbol="ETHUSDT",
        position_open=True,
        has_protective=False,
        fill_ts=100.0,
        now=116.0,
    )
    assert flatten is True
    assert reason == "UNPROTECTED_DEADLINE"
    early, _ = slots.should_flatten_unprotected(
        symbol="ETHUSDT",
        position_open=True,
        has_protective=False,
        fill_ts=100.0,
        now=110.0,
    )
    assert early is False


def test_unknown_streak_reduce_only_does_not_flatten(monkeypatch, tmp_path):
    monkeypatch.setenv("V5_PROTECTION_UNKNOWN_FAILS", "3")
    slots.clear_protection_book_unknown("ETHUSDT")
    assert slots.note_protection_book_unknown("ETHUSDT", now=1000.0) == 1
    assert slots.note_protection_book_unknown("ETHUSDT", now=1000.0) == 1
    assert slots.protection_unknown_reduce_only_due("ETHUSDT") is False
    assert slots.note_protection_book_unknown("ETHUSDT", now=1010.0) == 2
    assert slots.protection_unknown_reduce_only_due("ETHUSDT") is False
    flatten, reason = slots.should_flatten_unprotected(
        symbol="ETHUSDT",
        position_open=True,
        has_protective=False,
        fill_ts=1.0,
        now=2000.0,
        book_known=False,
    )
    assert flatten is False
    assert reason == "ALGO_BOOK_UNKNOWN"
    (tmp_path / "event_state.json").write_text(
        '{"mode":"NORMAL","reason":"","requested_by":"operator"}',
        encoding="utf-8",
    )
    slots.escalate_unconfirmed_protection("ETHUSDT", now=1020.0, state_dir=tmp_path)
    import json
    doc = json.loads((tmp_path / "event_state.json").read_text(encoding="utf-8"))
    assert doc["mode"] == "REDUCE_ONLY"
    assert doc["reason"].startswith("ProtectionBookUnknown:")
    (tmp_path / "event_state.json").write_text(
        '{"mode":"REDUCE_ONLY","reason":"KillSwitch:DRAWDOWN","requested_by":"risk_guards"}',
        encoding="utf-8",
    )
    slots.clear_protection_book_unknown("ETHUSDT", state_dir=tmp_path)
    kept = json.loads((tmp_path / "event_state.json").read_text(encoding="utf-8"))
    assert kept["mode"] == "REDUCE_ONLY"
    assert kept["requested_by"] == "risk_guards"
    (tmp_path / "event_state.json").write_text(
        '{"mode":"REDUCE_ONLY","reason":"ProtectionBookUnknown:ETHUSDT","requested_by":"protection_book"}',
        encoding="utf-8",
    )
    slots.note_protection_book_unknown("ETHUSDT", now=1030.0)
    slots.clear_protection_book_unknown("ETHUSDT", state_dir=tmp_path)
    released = json.loads((tmp_path / "event_state.json").read_text(encoding="utf-8"))
    assert released["mode"] == "NORMAL"
    assert released["reason"] == "ProtectionBookUnknown:recovered"
    assert slots.protection_unknown_reduce_only_due("ETHUSDT") is False
    assert slots.orders_for_symbol(None, "ETHUSDT") is None
    assert slots.orders_for_symbol(
        [{"symbol": "ETHUSDT", "type": "STOP_MARKET"}, {"symbol": "BTCUSDT"}],
        "ETHUSDT",
    ) == [{"symbol": "ETHUSDT", "type": "STOP_MARKET"}]


def test_open_time_unknown_protection_forces_reduce_only(tmp_path):
    import json

    (tmp_path / "event_state.json").write_text(
        '{"mode":"NORMAL","reason":"","requested_by":"operator"}',
        encoding="utf-8",
    )
    slots.clear_protection_book_unknown("FETUSDT")
    slots.escalate_unconfirmed_protection(
        "FETUSDT", now=1000.0, state_dir=tmp_path, force=True,
    )
    state = json.loads((tmp_path / "event_state.json").read_text(encoding="utf-8"))
    assert state["mode"] == "REDUCE_ONLY"
    assert state["reason"].startswith("ProtectionBookUnknown:FETUSDT")


def test_unknown_book_does_not_flatten(monkeypatch):
    monkeypatch.setenv("V5_PROTECTION_DEADLINE_S", "15")
    flatten, reason = slots.should_flatten_unprotected(
        symbol="XMRUSDT",
        position_open=True,
        has_protective=False,
        fill_ts=100.0,
        now=200.0,
        book_known=False,
    )
    assert flatten is False
    assert reason == "ALGO_BOOK_UNKNOWN"
    assert slots.protection_book_known(None, []) is False
    assert slots.protection_book_known([], None) is False
    assert slots.protection_book_known([], []) is True


def test_recent_local_stop_blocks_flatten(monkeypatch):
    monkeypatch.setenv("V5_PROTECTION_DEADLINE_S", "15")
    monkeypatch.setenv("V5_LOCAL_STOP_GRACE_S", "180")
    flatten, reason = slots.should_flatten_unprotected(
        symbol="XMRUSDT",
        position_open=True,
        has_protective=False,
        fill_ts=100.0,
        now=200.0,
        book_known=True,
        local_stop_ts=190.0,
    )
    assert flatten is False
    assert reason == ""
    assert slots.has_recent_local_stop(190.0, now=200.0) is True
    assert slots.has_recent_local_stop(10.0, now=200.0) is False


def test_stale_fill_before_stop_does_not_flatten():
    """Open fill is in, stop is not, and the cached open time is the previous trade."""
    now = 2_000_000.0
    stale = now - 10_000.0
    held, why = slots.unprotected_emergency_flatten(
        symbol="ENAUSDT",
        position_open=True,
        has_protective=False,
        book_known=True,
        cached_open_fill_ts=stale,
        now=now,
        inflight_open=False,
        reserved=True,
        locally_closed_overridden=True,
        exchange_update_ts=int((now - 8) * 1000),
    )
    assert held is False
    assert why == "OPEN_IN_PROGRESS"
    fresh_clock, clock_why = slots.unprotected_emergency_flatten(
        symbol="ENAUSDT",
        position_open=True,
        has_protective=False,
        book_known=True,
        cached_open_fill_ts=stale,
        now=now,
        inflight_open=False,
        reserved=False,
        locally_closed_overridden=True,
        exchange_update_ts=int((now - 8) * 1000),
    )
    assert fresh_clock is False
    assert clock_why == ""
    still_naked, naked_why = slots.unprotected_emergency_flatten(
        symbol="ENAUSDT",
        position_open=True,
        has_protective=False,
        book_known=True,
        cached_open_fill_ts=stale,
        now=now,
        inflight_open=False,
        reserved=False,
        locally_closed_overridden=False,
    )
    assert still_naked is True
    assert naked_why == "UNPROTECTED_DEADLINE"


def test_null_book_and_unconfirmed_close_do_not_flatten():
    now = 2_000_000.0
    null_book, null_why = slots.unprotected_emergency_flatten(
        symbol="ETHUSDT",
        position_open=True,
        has_protective=False,
        book_known=False,
        cached_open_fill_ts=now - 10_000.0,
        now=now,
    )
    assert null_book is False
    assert null_why == "ALGO_BOOK_UNKNOWN"
    held, why = slots.unprotected_emergency_flatten(
        symbol="OPUSDT",
        position_open=True,
        has_protective=False,
        book_known=True,
        cached_open_fill_ts=now - 10_000.0,
        now=now,
        close_unconfirmed=True,
    )
    assert held is False
    assert why == "CLOSE_UNCONFIRMED"


def test_stop_and_takeprofit_are_close_only():
    from exchange.binance_client import _close_only_side_params

    assert _close_only_side_params("LONG") == {"positionSide": "LONG"}
    assert _close_only_side_params("SHORT") == {"positionSide": "SHORT"}
    one_way = _close_only_side_params("BOTH")
    assert one_way["positionSide"] == "BOTH"
    assert one_way["reduceOnly"] == "true"
