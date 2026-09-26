"""Protection slot reservation and UNPROTECTED incident rules."""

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
