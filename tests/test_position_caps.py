"""持仓硬顶：计数、预留、超限裁剪。"""

from types import SimpleNamespace

from engine.live import position_caps as caps

from engine.position_rotation import PositionMetrics


class _SW:
    def __init__(self, exchange=None, agents=None, *, authoritative=True):
        self._state = SimpleNamespace(
            exchange_positions=exchange if exchange is not None else {},
            agents=agents or {},
        )
        self._live_agents = {}
        if authoritative:
            caps.mark_positions_authoritative(self)


def test_normalize_side():
    assert caps.normalize_side("BUY") == "LONG"
    assert caps.normalize_side("SELL") == "SHORT"
    assert caps.normalize_side("long") == "LONG"


def test_count_includes_exchange_and_reservation(monkeypatch):
    caps._RESERVATIONS.clear()
    caps._CLOSING.clear()
    exch = {
        "AAAUSDT": SimpleNamespace(quantity=1.0, side="BUY"),
        "BBBUSDT": SimpleNamespace(quantity=1.0, side="SELL"),
    }
    sw = _SW(exchange=exch)
    assert caps.count_open(sw) == 2
    assert caps.count_same_dir(sw, "LONG") == 1
    assert caps.count_same_dir(sw, "SHORT") == 1
    caps.reserve_open_slot("CCCUSDT", "LONG")
    assert caps.count_open(sw) == 3
    assert caps.count_same_dir(sw, "LONG") == 2
    caps.release_open_slot("CCCUSDT")
    assert caps.count_open(sw) == 2


def test_mark_closing_is_exclusive():
    caps._CLOSING.clear()
    assert caps.mark_closing("WLDUSDT") is True
    assert caps.mark_closing("WLDUSDT") is False
    assert caps.is_closing("WLDUSDT")
    caps.clear_closing("WLDUSDT")
    assert not caps.is_closing("WLDUSDT")


def test_ghost_agent_snapshot_ignored_when_exchange_present():
    caps._RESERVATIONS.clear()
    caps._CLOSING.clear()
    exch = {
        "AAAUSDT": SimpleNamespace(quantity=1.0, side="BUY"),
        "BBBUSDT": SimpleNamespace(quantity=1.0, side="SELL"),
    }
    ghosts = {
        "GHOST1USDT": SimpleNamespace(position_open=True, position_side="BUY", v5_state={}),
        "GHOST2USDT": SimpleNamespace(position_open=True, position_side="SELL", v5_state={}),
    }
    sw = _SW(exchange=exch, agents=ghosts)
    assert caps.count_open(sw) == 2
    assert caps.count_exchange_open(sw) == 2


def test_live_position_risk_pct_caps_golden_five(monkeypatch):
    from engine.live.helpers import live_position_risk_pct

    monkeypatch.setenv("V5_LIVE_RISK_PCT", "0.01")
    assert live_position_risk_pct(0.05) == 0.01
    assert live_position_risk_pct(0.006) == 0.006
    monkeypatch.delenv("V5_LIVE_RISK_PCT", raising=False)
    monkeypatch.setenv("RISK_PER_TRADE_PCT", "1.5")
    assert live_position_risk_pct(0.05) == 0.015


def test_pick_cull_victims_over_total(monkeypatch):
    caps._RESERVATIONS.clear()
    caps._CLOSING.clear()
    monkeypatch.setenv("V5_MAX_CONCURRENT_POSITIONS", "6")
    monkeypatch.setenv("V5_MAX_SAME_DIRECTION", "4")

    # 7 longs-ish via exchange
    exch = {
        f"S{i}USDT": SimpleNamespace(quantity=1.0, side="BUY")
        for i in range(7)
    }
    sw = _SW(exchange=exch)

    # monkeypatch collect metrics scoring via inject agents with pnl
    def _fake_collect(sw0, exclude_symbol=""):
        out = []
        for i in range(7):
            # S0 weakest
            out.append(
                PositionMetrics(
                    f"S{i}USDT",
                    "LONG",
                    roi_pct=-20.0 + i * 5.0,
                    best_roi_pct=5.0,
                    hold_hours=2.0,
                    omega_now=0.3,
                    tier="B",
                )
            )
        return out

    monkeypatch.setattr("engine.position_rotation.collect_open_metrics", _fake_collect)
    victims = caps.pick_cull_victims(sw, max_total=6, max_same=4)
    assert len(victims) >= 1
    assert "S0USDT" in victims  # lowest score first


def test_empty_exchange_book_does_not_count_snapshot_ghosts():
    """Empty exchange book is flat, not unavailable. Snapshots are not slots."""
    caps._RESERVATIONS.clear()
    caps._CLOSING.clear()
    ghosts = {
        name: SimpleNamespace(
            position_open=True,
            position_side=side,
            v5_state={"position": {"side": side, "confirmed": False}},
        )
        for name, side in (
            ("ETHUSDT", "SELL"),
            ("HYPEUSDT", "BUY"),
            ("LINKUSDT", "SELL"),
            ("NEARUSDT", "SELL"),
            ("OPUSDT", "BUY"),
            ("SUIUSDT", "BUY"),
            ("XMRUSDT", "SELL"),
        )
    }
    sw = _SW(exchange={}, agents=ghosts)
    assert caps.count_exchange_open(sw) == 0
    assert caps.count_open(sw) == 0
    assert caps.list_open_positions(sw) == []
    caps.reserve_open_slot("NEWUSDT", "LONG")
    assert caps.count_open(sw) == 1
    assert caps.list_open_positions(sw) == [("NEWUSDT", "LONG")]
    caps.release_open_slot("NEWUSDT")
    assert caps.count_open(sw) == 0


def test_empty_exchange_ignores_unconfirmed_live_paper():
    """Local _try_open paper (confirmed=False, qty=0) must not occupy a cap slot."""
    caps._RESERVATIONS.clear()
    caps._CLOSING.clear()
    sw = _SW(exchange={}, agents={})
    paper = SimpleNamespace(
        has_position=True,
        _position=SimpleNamespace(side="LONG", confirmed=False, position_qty=0.0),
    )
    sw._live_agents = {
        "ETHUSDT": SimpleNamespace(
            trader=paper,
            state=SimpleNamespace(position_open=True, position_side="BUY"),
        )
    }
    assert caps.count_open(sw) == 0
    filled = SimpleNamespace(
        has_position=True,
        _position=SimpleNamespace(side="SHORT", confirmed=True, position_qty=1.25),
    )
    sw._live_agents["BTCUSDT"] = SimpleNamespace(
        trader=filled,
        state=SimpleNamespace(position_open=True, position_side="SELL"),
    )
    assert caps.list_open_positions(sw) == [("BTCUSDT", "SHORT")]
    assert caps.count_open(sw) == 1

def test_account_snapshot_none_is_unknown_empty_list_is_flat():
    assert caps.positions_from_account_info(None) is None
    assert caps.positions_from_account_info({}) is None
    assert caps.positions_from_account_info({"totalWalletBalance": "1"}) is None
    assert caps.positions_from_account_info({"positions": []}) == []
    rows = caps.positions_from_account_info({
        "positions": [{"symbol": "SUIUSDT", "positionAmt": "1.2"}],
    })
    assert rows is not None and len(rows) == 1


def test_has_open_reservation_ttl():
    caps._RESERVATIONS.clear()
    assert caps.has_open_reservation("LTCUSDT") is False
    caps.reserve_open_slot("LTCUSDT", "LONG", ttl_s=30.0)
    assert caps.has_open_reservation("LTCUSDT") is True
    caps.release_open_slot("LTCUSDT")
    assert caps.has_open_reservation("LTCUSDT") is False


def test_empty_account_snapshot_not_usable_when_local_still_open():
    assert caps.account_snapshot_usable([], local_open_n=0) is True
    assert caps.account_snapshot_usable([], local_open_n=3) is False
    assert caps.account_snapshot_usable(None, local_open_n=0) is False
    assert caps.account_snapshot_usable(
        [{"symbol": "ETHUSDT", "positionAmt": "-0.4"}],
        local_open_n=1,
    ) is True


def test_stale_cache_does_not_count_as_local_open():
    """Ghost exchange_positions row must not inflate local_open_n after user flatten."""
    from types import SimpleNamespace

    agents = {
        "ORDIUSDT": SimpleNamespace(
            state=SimpleNamespace(position_open=False),
            trader=SimpleNamespace(has_position=False),
        ),
        "ETHUSDT": SimpleNamespace(
            state=SimpleNamespace(position_open=True),
            trader=SimpleNamespace(has_position=True),
        ),
    }
    assert caps.agent_believes_open(agents["ORDIUSDT"]) is False
    assert caps.agent_believes_open(agents["ETHUSDT"]) is True
    assert caps.count_local_agent_opens(agents) == 1
    assert caps.local_open_symbols(agents) == ["ETHUSDT"]
    assert caps.account_snapshot_usable([], local_open_n=caps.count_local_agent_opens(
        {"ORDIUSDT": agents["ORDIUSDT"]}
    )) is True


def test_normalize_account_snapshot_unrealized_profit_alias():
    n = caps.normalize_exchange_position_row({
        "symbol": "ethusdt",
        "positionAmt": "-0.409",
        "entryPrice": "2461.47",
        "unrealizedProfit": "-0.1752",
        "leverage": "18",
        "isolatedWallet": "55.93",
    })
    assert n["symbol"] == "ETHUSDT"
    assert abs(n["unRealizedProfit"] - (-0.1752)) < 1e-9
    assert n["markPrice"] == 0.0
    assert n["liquidationPrice"] == 0.0
    filled = caps.apply_mark_fallback(n, 2459.49)
    assert float(filled["markPrice"]) == 2459.49
    assert abs(float(filled["unRealizedProfit"]) - (-0.1752)) < 1e-9


def test_apply_mark_fallback_computes_pnl_when_api_omits_it():
    row = {
        "symbol": "SUIUSDT",
        "positionAmt": "870.5",
        "entryPrice": "0.7594",
        "unrealizedProfit": "0",
    }
    filled = caps.apply_mark_fallback(row, 0.7588)
    assert abs(float(filled["unRealizedProfit"]) - ((0.7588 - 0.7594) * 870.5)) < 1e-6


def test_timeout_without_account_snapshot_stays_unknown():
    caps._RESERVATIONS.clear()
    caps._CLOSING.clear()
    sw = _SW(exchange={}, authoritative=False)
    caps.mark_positions_unknown("positions_fetch_timeout_or_fail", sw)
    assert caps.positions_book_unknown(sw) is True
    ok, reason, total, same = __import__("asyncio").run(
        caps.acquire_open_permit(sw, symbol="SUIUSDT", side="LONG")
    )
    assert ok is False
    assert reason == "POSITIONS_UNKNOWN"


def test_account_positions_list_can_authoritative_even_if_empty():
    caps._RESERVATIONS.clear()
    caps._CLOSING.clear()
    sw = _SW(exchange={}, authoritative=False)
    caps.mark_positions_unknown("positions_fetch_timeout_or_fail", sw)
    rows = caps.positions_from_account_info({"positions": []})
    assert rows == []
    caps.mark_positions_authoritative(sw)
    assert caps.positions_book_unknown(sw) is False
    assert caps.count_open(sw) == 0


def test_merge_position_mark_detail_does_not_zero_open_row():
    raw = {
        "symbol": "NEARUSDT",
        "positionAmt": "250",
        "entryPrice": "1.87",
        "unrealizedProfit": "16.49",
        "leverage": "12",
        "isolatedWallet": "38.83",
    }
    detail = {
        "symbol": "NEARUSDT",
        "positionAmt": "0",
        "entryPrice": "0",
        "markPrice": "1.9367",
        "liquidationPrice": "0",
        "positionSide": "SHORT",
        "unRealizedProfit": "0",
    }
    merged = caps.merge_position_mark_detail(raw, detail)
    n = caps.normalize_exchange_position_row(merged)
    assert abs(float(n["positionAmt"]) - 250.0) < 1e-9
    assert abs(float(n["entryPrice"]) - 1.87) < 1e-9
    assert abs(float(n["markPrice"]) - 1.9367) < 1e-6


def test_prefer_open_position_row_keeps_nonzero():
    long_row = {"symbol": "AVAXUSDT", "positionAmt": "53", "entryPrice": "7.34"}
    flat_short = {"symbol": "AVAXUSDT", "positionAmt": "0", "entryPrice": "0", "markPrice": "7.46"}
    kept = caps.prefer_open_position_row(long_row, flat_short)
    n = caps.normalize_exchange_position_row(kept)
    assert abs(float(n["positionAmt"]) - 53.0) < 1e-9
    flipped = caps.prefer_open_position_row(flat_short, long_row)
    n2 = caps.normalize_exchange_position_row(flipped)
    assert abs(float(n2["positionAmt"]) - 53.0) < 1e-9


def _weak_dec(bias: str):
    class _Dec:
        directional_bias = bias

    return _Dec()


def test_weak_down_blocks_second_reverse_long_not_aligned_short(monkeypatch):
    from engine.orthogonal.constants import BIAS_WEAK_DOWN
    import engine.orthogonal.runtime as rt

    monkeypatch.setattr(rt, "last_portfolio_decision", lambda: _weak_dec(BIAS_WEAK_DOWN))
    monkeypatch.setenv("V5_OSCILLATING_TREND_BLOCK_COUNTER", "0")
    monkeypatch.setenv("V5_WEAK_BIAS_COUNTER_MAX", "1")
    caps._RESERVATIONS.clear()
    caps._CLOSING.clear()
    exch = {
        "ETHUSDT": SimpleNamespace(quantity=1.0, side="BUY"),
        "BNBUSDT": SimpleNamespace(quantity=1.0, side="SELL"),
        "SOLUSDT": SimpleNamespace(quantity=1.0, side="SELL"),
    }
    sw = _SW(exchange=exch)
    ok, reason, _, _ = __import__("asyncio").run(
        caps.acquire_open_permit(sw, symbol="LTCUSDT", side="LONG")
    )
    assert ok is False
    assert "WeakBiasCounterCap" in reason
    assert "LONG=1>=1" in reason
    caps.release_open_slot("LTCUSDT")
    ok_s, reason_s, _, _ = __import__("asyncio").run(
        caps.acquire_open_permit(sw, symbol="LTCUSDT", side="SHORT")
    )
    assert ok_s is True, reason_s
    caps.release_open_slot("LTCUSDT")


def test_weak_up_blocks_second_reverse_short_allows_long(monkeypatch):
    from engine.orthogonal.constants import BIAS_WEAK_UP
    import engine.orthogonal.runtime as rt

    monkeypatch.setattr(rt, "last_portfolio_decision", lambda: _weak_dec(BIAS_WEAK_UP))
    monkeypatch.setenv("V5_OSCILLATING_TREND_BLOCK_COUNTER", "0")
    monkeypatch.setenv("V5_WEAK_BIAS_COUNTER_MAX", "1")
    caps._RESERVATIONS.clear()
    caps._CLOSING.clear()
    exch = {"ETHUSDT": SimpleNamespace(quantity=1.0, side="SELL")}
    sw = _SW(exchange=exch)
    ok, reason, _, _ = __import__("asyncio").run(
        caps.acquire_open_permit(sw, symbol="SOLUSDT", side="SHORT")
    )
    assert ok is False
    assert "WeakBiasCounterCap" in reason
    ok_l, why_l, _, _ = __import__("asyncio").run(
        caps.acquire_open_permit(sw, symbol="SOLUSDT", side="LONG")
    )
    assert ok_l is True, why_l
    caps.release_open_slot("SOLUSDT")


def test_bias_none_does_not_apply_weak_counter_cap(monkeypatch):
    from engine.orthogonal.constants import BIAS_NONE
    import engine.orthogonal.runtime as rt

    monkeypatch.setattr(rt, "last_portfolio_decision", lambda: _weak_dec(BIAS_NONE))
    monkeypatch.setenv("V5_P0_DIRECTIONAL_GUARD", "0")
    monkeypatch.setenv("V5_OSCILLATING_TREND_BLOCK_COUNTER", "0")
    monkeypatch.setenv("V5_WEAK_BIAS_COUNTER_MAX", "1")
    caps._RESERVATIONS.clear()
    caps._CLOSING.clear()
    exch = {"ETHUSDT": SimpleNamespace(quantity=1.0, side="BUY")}
    sw = _SW(exchange=exch)
    ok, reason, _, _ = __import__("asyncio").run(
        caps.acquire_open_permit(sw, symbol="SOLUSDT", side="LONG")
    )
    assert ok is True, reason
    caps.release_open_slot("SOLUSDT")


def test_weak_counter_reservation_blocks_second_reverse(monkeypatch):
    from engine.orthogonal.constants import BIAS_WEAK_DOWN
    import engine.orthogonal.runtime as rt

    monkeypatch.setattr(rt, "last_portfolio_decision", lambda: _weak_dec(BIAS_WEAK_DOWN))
    monkeypatch.setenv("V5_OSCILLATING_TREND_BLOCK_COUNTER", "0")
    monkeypatch.setenv("V5_WEAK_BIAS_COUNTER_MAX", "1")
    caps._RESERVATIONS.clear()
    caps._CLOSING.clear()
    sw = _SW(exchange={})
    ok1, why1, _, _ = __import__("asyncio").run(
        caps.acquire_open_permit(sw, symbol="ETHUSDT", side="LONG")
    )
    assert ok1 is True, why1
    ok2, why2, _, _ = __import__("asyncio").run(
        caps.acquire_open_permit(sw, symbol="SOLUSDT", side="LONG")
    )
    assert ok2 is False
    assert "WeakBiasCounterCap" in why2
    caps.release_open_slot("ETHUSDT")


def test_weak_counter_does_not_flatten_existing_extra_reverse(monkeypatch):
    from engine.orthogonal.constants import BIAS_WEAK_DOWN
    from engine.orthogonal.directional_guard import DirectionalGuardManager
    import engine.orthogonal.runtime as rt

    DirectionalGuardManager.reset()
    monkeypatch.setattr(rt, "last_portfolio_decision", lambda: _weak_dec(BIAS_WEAK_DOWN))
    monkeypatch.setenv("V5_OSCILLATING_TREND_BLOCK_COUNTER", "0")
    monkeypatch.setenv("V5_WEAK_BIAS_COUNTER_MAX", "1")
    monkeypatch.setenv("V5_COUNTER_CULL_ENABLE", "1")
    caps._RESERVATIONS.clear()
    caps._CLOSING.clear()
    exch = {
        "ETHUSDT": SimpleNamespace(quantity=1.0, side="BUY"),
        "SOLUSDT": SimpleNamespace(quantity=1.0, side="BUY"),
        "BNBUSDT": SimpleNamespace(quantity=1.0, side="SELL"),
    }
    sw = _SW(exchange=exch)

    def _fake_collect(sw0, exclude_symbol=""):
        return [
            PositionMetrics("ETHUSDT", "LONG", roi_pct=-20.0, best_roi_pct=0.0, hold_hours=2.0, omega_now=0.3, tier="B"),
            PositionMetrics("SOLUSDT", "LONG", roi_pct=-5.0, best_roi_pct=0.0, hold_hours=1.0, omega_now=0.8, tier="B"),
            PositionMetrics("BNBUSDT", "SHORT", roi_pct=1.0, best_roi_pct=2.0, hold_hours=1.0, omega_now=1.2, tier="B"),
        ]

    monkeypatch.setattr("engine.position_rotation.collect_open_metrics", _fake_collect)
    victims = caps.pick_cull_victims(sw)
    assert victims == []
    ok, reason, _, _ = __import__("asyncio").run(
        caps.acquire_open_permit(sw, symbol="LTCUSDT", side="LONG")
    )
    assert ok is False
    assert "WeakBiasCounterCap" in reason


def test_should_refresh_positions_bulk_when_unknown():
    assert caps.should_refresh_positions_bulk(
        sync_mode="smart",
        now_ts=1000.0,
        last_bulk_ts=999.0,
        bulk_refresh_s=600.0,
        cached_positions={"DOGEUSDT": {}},
        book_unknown=True,
    ) is True
    assert caps.should_refresh_positions_bulk(
        sync_mode="smart",
        now_ts=1000.0,
        last_bulk_ts=900.0,
        bulk_refresh_s=600.0,
        cached_positions={"DOGEUSDT": {}},
        book_unknown=False,
    ) is False
    assert caps.should_refresh_positions_bulk(
        sync_mode="smart",
        now_ts=1000.0,
        last_bulk_ts=100.0,
        bulk_refresh_s=600.0,
        cached_positions={"DOGEUSDT": {}},
        book_unknown=False,
    ) is True
    assert caps.should_refresh_positions_bulk(
        sync_mode="smart",
        now_ts=1000.0,
        last_bulk_ts=999.0,
        bulk_refresh_s=600.0,
        cached_positions=None,
        book_unknown=False,
    ) is True
    assert caps.should_refresh_positions_bulk(sync_mode="bulk", book_unknown=False, cached_positions={"X": {}}) is True


def test_positions_bulk_query_symbols_unknown_recovery():
    uni = ["DOGEUSDT", "ETHUSDT", "BTCUSDT"]
    assert caps.positions_bulk_query_symbols(uni, book_unknown=True, local_open_syms=["DOGEUSDT"]) == ["DOGEUSDT"]
    assert caps.positions_bulk_query_symbols(uni, book_unknown=True, local_open_syms=[]) == uni
    assert caps.positions_bulk_query_symbols(uni, book_unknown=False, local_open_syms=["DOGEUSDT"]) == uni


def test_stamp_bulk_positions_sync_ts_only_on_success():
    assert caps.stamp_bulk_positions_sync_ts(ok=True, now_ts=50.0, prev_ts=10.0) == 50.0
    assert caps.stamp_bulk_positions_sync_ts(ok=False, now_ts=50.0, prev_ts=10.0) == 10.0


def test_live_universe_symbols_dedup_skip_empty():
    assert caps.live_universe_symbols(["dogeusdt", "DOGEUSDT", "", "ethusdt"]) == ["DOGEUSDT", "ETHUSDT"]
    assert caps.live_universe_symbols([]) == []


def test_cull_open_pause_blocks_new_permit(monkeypatch):
    monkeypatch.setenv("V5_CAP_CULL_OPEN_PAUSE_S", "600")
    monkeypatch.setenv("V5_RISK_OFF_BLOCK_COUNTER", "0")
    caps.clear_cull_open_pause()
    caps._RESERVATIONS.clear()
    caps._CLOSING.clear()
    sw = _SW(exchange={})
    ok, why, _, _ = __import__("asyncio").run(
        caps.acquire_open_permit(sw, symbol="ETHUSDT", side="SHORT")
    )
    assert ok is True, why
    caps.release_open_slot("ETHUSDT")
    caps.mark_cull_open_pause(n_victims=3)
    ok2, why2, _, _ = __import__("asyncio").run(
        caps.acquire_open_permit(sw, symbol="ETHUSDT", side="SHORT")
    )
    assert ok2 is False
    assert "CapCullOpenPause" in why2
    caps.clear_cull_open_pause()


def test_same_dir_overflow_culls_only_overflow_side(monkeypatch):
    from engine.orthogonal.constants import BIAS_WEAK_DOWN
    import engine.orthogonal.runtime as rt

    monkeypatch.setattr(rt, "last_portfolio_decision", lambda: _weak_dec(BIAS_WEAK_DOWN))
    monkeypatch.setenv("V5_MAX_CONCURRENT_POSITIONS", "7")
    monkeypatch.setenv("V5_MAX_SAME_DIRECTION", "4")
    monkeypatch.setenv("V5_COUNTER_CULL_ENABLE", "1")
    monkeypatch.setenv("V5_WEAK_BIAS_COUNTER_MAX", "1")
    caps._RESERVATIONS.clear()
    caps._CLOSING.clear()
    exch = {
        "ETHUSDT": SimpleNamespace(quantity=1.0, side="SELL"),
        "HYPEUSDT": SimpleNamespace(quantity=1.0, side="SELL"),
        "BNBUSDT": SimpleNamespace(quantity=1.0, side="SELL"),
        "SOLUSDT": SimpleNamespace(quantity=1.0, side="SELL"),
        "SUIUSDT": SimpleNamespace(quantity=1.0, side="SELL"),
        "WLDUSDT": SimpleNamespace(quantity=1.0, side="BUY"),
    }
    sw = _SW(exchange=exch)

    def _fake_collect(sw0, exclude_symbol=""):
        return [
            PositionMetrics("WLDUSDT", "LONG", roi_pct=-30.0, best_roi_pct=0.0, hold_hours=0.1, omega_now=0.4, tier="B"),
            PositionMetrics("ETHUSDT", "SHORT", roi_pct=-5.0, best_roi_pct=0.0, hold_hours=1.0, omega_now=0.8, tier="B"),
            PositionMetrics("HYPEUSDT", "SHORT", roi_pct=-4.0, best_roi_pct=0.0, hold_hours=1.0, omega_now=0.8, tier="B"),
            PositionMetrics("BNBUSDT", "SHORT", roi_pct=-3.0, best_roi_pct=0.0, hold_hours=1.0, omega_now=0.8, tier="B"),
            PositionMetrics("SOLUSDT", "SHORT", roi_pct=-2.0, best_roi_pct=0.0, hold_hours=1.0, omega_now=0.8, tier="B"),
            PositionMetrics("SUIUSDT", "SHORT", roi_pct=-1.0, best_roi_pct=0.0, hold_hours=1.0, omega_now=0.8, tier="B"),
        ]

    monkeypatch.setattr("engine.position_rotation.collect_open_metrics", _fake_collect)
    victims = caps.pick_cull_victims(sw, max_total=7, max_same=4)
    assert "WLDUSDT" not in victims
    assert len(victims) == 1
    assert victims[0].endswith("USDT")
    assert victims[0] != "WLDUSDT"

