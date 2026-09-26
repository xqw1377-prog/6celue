"""BTC_SHOCK_REVERSAL_V1 — short-horizon risk event, not a trend tag."""

from __future__ import annotations

from engine.btc_shock_reversal import (
    BtcShockReversalManager,
    BtcShockSnapshot,
    DIR_CHOP,
    DIR_DOWN,
    DIR_UP,
    EVT_CONT_DOWN,
    EVT_NONE,
    EVT_REV_DOWN,
    EVT_REV_UP,
    LEVEL_CONFIRMED,
    LEVEL_EXTREME,
    LEVEL_WATCH,
    REL_ADVERSE,
    REL_FAVORABLE,
    blocks_new_open,
    classify_event,
    dynamic_abs_threshold,
    position_exit_action,
    position_relation,
    pre_shock_direction,
    resonance_from_returns,
)


def test_dynamic_threshold_calm_vs_volatile():
    assert abs(dynamic_abs_threshold(0.0012, floor=0.0045, k=3.0) - 0.0045) < 1e-12
    assert abs(dynamic_abs_threshold(0.0030, floor=0.0045, k=3.0) - 0.0090) < 1e-12


def test_classify_reversal_vs_continuation_vs_chop():
    assert classify_event(DIR_UP, DIR_DOWN) == EVT_REV_DOWN
    assert classify_event(DIR_DOWN, DIR_UP) == EVT_REV_UP
    assert classify_event(DIR_DOWN, DIR_DOWN) == EVT_CONT_DOWN
    assert classify_event(DIR_CHOP, DIR_DOWN) == EVT_NONE
    assert pre_shock_direction(0.001, 0.72) == DIR_CHOP


def test_favorable_shock_does_not_exit():
    snap = BtcShockSnapshot(
        score=84.0,
        level=LEVEL_EXTREME,
        event=EVT_REV_DOWN,
        shock_dir=DIR_DOWN,
        pre_dir=DIR_UP,
    )
    assert position_relation("SHORT", DIR_DOWN) == REL_FAVORABLE
    assert position_exit_action(side="SHORT", current_r=-0.4, snap=snap) == "none"
    assert position_exit_action(side="LONG", current_r=-0.4, snap=snap) == "full_close"


def test_continuation_does_not_exit():
    snap = BtcShockSnapshot(
        score=84.0,
        level=LEVEL_EXTREME,
        event=EVT_CONT_DOWN,
        shock_dir=DIR_DOWN,
        pre_dir=DIR_DOWN,
    )
    assert position_exit_action(side="LONG", current_r=-0.4, snap=snap) == "none"


def test_watch_only_blocks_adverse_open():
    snap = BtcShockSnapshot(
        score=55.0,
        level=LEVEL_WATCH,
        event=EVT_REV_DOWN,
        shock_dir=DIR_DOWN,
        pre_dir=DIR_UP,
    )
    assert blocks_new_open("LONG", snap) is True
    assert blocks_new_open("SHORT", snap) is False
    assert position_exit_action(side="LONG", current_r=-0.5, snap=snap) == "none"


def test_confirmed_profit_tightens_only():
    snap = BtcShockSnapshot(
        score=70.0,
        level=LEVEL_CONFIRMED,
        event=EVT_REV_DOWN,
        shock_dir=DIR_DOWN,
        pre_dir=DIR_UP,
    )
    assert position_exit_action(side="LONG", current_r=0.4, snap=snap) == "tighten_be"
    assert position_exit_action(side="LONG", current_r=-0.2, snap=snap) == "none"


def test_extreme_ladder():
    snap = BtcShockSnapshot(
        score=84.0,
        level=LEVEL_EXTREME,
        event=EVT_REV_DOWN,
        shock_dir=DIR_DOWN,
        pre_dir=DIR_UP,
    )
    assert position_relation("LONG", DIR_DOWN) == REL_ADVERSE
    assert position_exit_action(side="LONG", current_r=1.2, snap=snap) == "reduce_70"
    assert position_exit_action(side="LONG", current_r=0.7, snap=snap) == "reduce_50"
    assert position_exit_action(side="LONG", current_r=0.2, snap=snap) == "tighten_be"
    assert position_exit_action(side="LONG", current_r=-0.1, snap=snap) == "full_close"


def test_resonance_needs_market_not_just_count():
    alts = {f"ALT{i}USDT": -0.01 for i in range(19)}
    alts["ETHUSDT"] = -0.012
    alts["SOLUSDT"] = 0.004
    w = {k: 1.0 for k in alts}
    w["ETHUSDT"] = 50.0
    reso = resonance_from_returns(alts, DIR_DOWN, weights=w)
    assert reso["n"] >= 20
    assert reso["breadth"] > 0.8
    assert reso["vw_breadth"] > 0.7


def test_manager_insufficient_ticks_is_normal():
    BtcShockReversalManager.reset()
    snap = BtcShockReversalManager.get().evaluate(ts=1_700_000_000)
    assert snap.level == "NORMAL"
    assert snap.reason == "insufficient_btc_ticks"
    BtcShockReversalManager.reset()


def test_merge_live_quotes_agent_marks_override_stale_ticker():
    from engine.btc_shock_reversal import merge_live_quotes

    quotes, weights = merge_live_quotes(
        {"BTCUSDT": {"lastPrice": "1", "quoteVolume": "9"}},
        {"BTCUSDT": 77000.0, "ETHUSDT": 2500.0},
    )
    assert quotes["BTCUSDT"] == 77000.0
    assert quotes["ETHUSDT"] == 2500.0
    assert weights["BTCUSDT"] == 9.0


def test_agent_marks_keep_shock_snapshot_fresh():
    import time
    from engine.live.fact_snapshot import snapshot_is_fresh
    from engine.btc_shock_reversal import merge_live_quotes

    BtcShockReversalManager.reset()
    mgr = BtcShockReversalManager.get()
    now = time.time()
    quotes, weights = merge_live_quotes(None, {"BTCUSDT": 77000.0, "ETHUSDT": 2500.0})
    for i in range(12):
        mgr.feed_quotes(quotes, ts=now - (12 - i) * 20.0, weights=weights)
    snap = mgr.evaluate(ts=now)
    ok, why = snapshot_is_fresh(snap, now=now, ttl_s=180.0)
    assert ok, why
    BtcShockReversalManager.reset()


def test_disabled_never_exits(monkeypatch):
    monkeypatch.setenv("V5_BTC_SHOCK_REVERSAL_ENABLE", "0")
    snap = BtcShockSnapshot(
        score=90.0,
        level=LEVEL_EXTREME,
        event=EVT_REV_DOWN,
        shock_dir=DIR_DOWN,
        pre_dir=DIR_UP,
    )
    assert position_exit_action(side="LONG", current_r=-1.0, snap=snap) == "none"
    assert blocks_new_open("LONG", snap) is False
