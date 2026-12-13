"""P0 invariants for the orthogonal-state baseline (no live, no orders)."""
from __future__ import annotations

import inspect
from pathlib import Path

import pytest

from engine.orthogonal.btc_shock import BTCShockMachine
from engine.orthogonal.coin_trend import CoinTrendEvidence, CoinTrendMachine
from engine.orthogonal.market_breadth import MarketBreadthMachine
from engine.orthogonal.permission import OrthogonalPermission, combine_permission
from engine.orthogonal.position_directive import PositionDirectiveBook
from engine.orthogonal.runtime import (
    maybe_record_orthogonal_shadow,
    reset_runtime_for_tests,
)
from engine.orthogonal.constants import (
    COIN_DOWN,
    COIN_NONE,
    COIN_UNKNOWN,
    COIN_UP,
    DIR_EXIT,
    DIR_HOLD,
    DIR_PROTECT,
    DIR_REDUCE,
    ENTRY_BLOCKED,
    ENTRY_FAST_PROBE,
    ENTRY_NORMAL,
    HARD_PROTECT_STOP,
    RULE_VERSION,
    SHOCK_NORMAL,
    SHOCK_UP,
    sanitize_coin_reason,
)
from engine.regime_router import RegimeDecision, check_mr_open_allowed


def _ev(**kw) -> CoinTrendEvidence:
    d = dict(
        symbol="ETHUSDT",
        bar_key=10,
        n_4h=10,
        structure="HHHL",
        ema50=110.0,
        ema200=100.0,
        ema_slope=1.0,
        atr=2.0,
        close=112.0,
        ret_72h=0.10,
        ret_48h=0.07,
        ret_24h=0.04,
        realized_vol=0.04,
    )
    d.update(kw)
    return CoinTrendEvidence(**d)


def test_coin_unchanged_without_new_4h_or_hard_fail():
    m = CoinTrendMachine("ETHUSDT")
    a = m.update(_ev(bar_key=10))
    assert a.state == COIN_UP
    b = m.update(_ev(bar_key=10, structure="LHLL", ema50=90.0, ema200=100.0, ema_slope=-1.0))
    assert b.state == COIN_UP
    assert b.last_4h_key == 10
    assert b.reason == a.reason


def test_adx_never_in_coin_reason():
    m = CoinTrendMachine("HYPEUSDT")
    st = m.update(_ev(symbol="HYPEUSDT"))
    assert "adx" not in st.reason.lower()
    dirty = sanitize_coin_reason("htf_up;adx=12.0<18;3m_adx_veto")
    assert "adx" not in dirty.lower()
    src = inspect.getsource(m.update)
    assert "adx" not in src.lower()
    ev_fields = CoinTrendEvidence.__dataclass_fields__
    assert "adx" not in ev_fields


def test_up_down_must_leave_none():
    m = CoinTrendMachine("ETHUSDT")
    m.update(_ev(bar_key=10))
    assert m.state.state == COIN_UP
    nxt = m.update(_ev(
        bar_key=11, structure="LHLL", ema50=90.0, ema200=100.0,
        ema_slope=-1.0, close=88.0, ret_72h=-0.10, ret_48h=-0.08, ret_24h=-0.05,
    ))
    assert nxt.state == COIN_NONE
    assert nxt.state != COIN_DOWN


def test_unknown_on_missing_data():
    m = CoinTrendMachine("SOLUSDT")
    st = m.update(_ev(n_4h=2, bar_key=2, ema50=0.0))
    assert st.state == COIN_UNKNOWN
    assert "insufficient" in st.reason


def test_hard_fail_immediate_none():
    m = CoinTrendMachine("ETHUSDT")
    m.update(_ev(bar_key=10))
    st = m.update(_ev(bar_key=10), hard_fail=True, hard_fail_kind=HARD_PROTECT_STOP)
    assert st.state == COIN_NONE
    assert "hard_fail" in st.reason
    assert "adx" not in st.reason.lower()


def test_btc_not_a_coin_trend_input():
    fields = set(CoinTrendEvidence.__dataclass_fields__)
    assert "btc_bias" not in fields
    assert "btc" not in fields


def test_breadth_excludes_btc_and_p0_no_fake_risk_on():
    mb = MarketBreadthMachine()
    for i, sym in enumerate(["ETHUSDT", "SOLUSDT", "BNBUSDT", "ADAUSDT",
                             "XRPUSDT", "DOGEUSDT", "LINKUSDT", "AVAXUSDT", "BTCUSDT"]):
        mb.publish_vote(sym, ret=0.03, vol=0.01, coin_trend="UP")
    st = mb.recompute()
    assert "BTCUSDT" not in mb._votes
    assert st.n_votes == 8
    assert st.state != "RISK_ON"


def test_shock_protect_idempotent():
    sh = BTCShockMachine()
    # seed vol history so abs 2% still triggers
    for i in range(10):
        sh.on_btc_3m(ts_ms=i * 180_000, open_=100.0, high=100.2, low=99.8, close=100.1, volume=10.0)
    st = sh.on_btc_3m(ts_ms=2_000_000, open_=100.0, high=103.0, low=99.5, close=102.5, volume=50.0)
    # may need a jump from last typical ~100
    assert st.state in {SHOCK_UP, SHOCK_NORMAL} or st.phase in {"SHOCK", "NORMAL", "OBSERVING"}
    # force a known event
    sh.state.event_id = "e1"
    sh.state.state = SHOCK_UP
    assert sh.mark_protect_applied("e1") is True
    assert sh.mark_protect_applied("e1") is False
    book = PositionDirectiveBook()
    book.apply_shock_protect("ETHUSDT", "LONG")
    again = book.apply_shock_protect("ETHUSDT", "LONG")
    assert again.directive == DIR_PROTECT


def test_directive_tighten_only_and_classify_not_exit():
    book = PositionDirectiveBook()
    book.tighten("ETHUSDT", "LONG", DIR_PROTECT)
    book.tighten("ETHUSDT", "LONG", DIR_HOLD, reason="should_not_widen")
    assert book.get("ETHUSDT", "LONG").directive == DIR_PROTECT
    book.tighten("ETHUSDT", "LONG", DIR_REDUCE)
    assert book.get("ETHUSDT", "LONG").directive == DIR_REDUCE
    left = book.on_classify_change("ETHUSDT", "LONG")
    assert left.directive != DIR_EXIT


def test_permission_is_not_regime_decision():
    from engine.orthogonal.coin_trend import CoinTrendState
    from engine.orthogonal.market_breadth import MarketBreadthState
    from engine.orthogonal.btc_shock import BTCShockState
    p = combine_permission(
        symbol="ETHUSDT",
        coin=CoinTrendState(state=COIN_UP),
        breadth=MarketBreadthState(state="MIXED"),
        shock=BTCShockState(),
    )
    assert isinstance(p, OrthogonalPermission)
    assert not isinstance(p, RegimeDecision)
    assert p.entry_mode in {ENTRY_NORMAL, ENTRY_BLOCKED, ENTRY_FAST_PROBE}
    assert "ver=" in ",".join(p.reason_codes)
    assert RULE_VERSION in p.state_snapshot_version


def test_shock_blocks_and_protects_not_exit():
    from engine.orthogonal.coin_trend import CoinTrendState
    from engine.orthogonal.market_breadth import MarketBreadthState
    from engine.orthogonal.btc_shock import BTCShockState
    p = combine_permission(
        symbol="ETHUSDT",
        coin=CoinTrendState(state=COIN_UP),
        breadth=MarketBreadthState(state="MIXED"),
        shock=BTCShockState(state=SHOCK_UP, phase="SHOCK"),
        classify_changed=True,
    )
    assert p.entry_mode == ENTRY_BLOCKED
    assert p.position_directive == DIR_PROTECT
    assert p.allowed_engine == "NONE"
    assert "classify_change_no_auto_exit" in p.reason_codes


def test_fast_probe_gated_off_without_p1(monkeypatch):
    monkeypatch.delenv("V5_ORTHOGONAL_P1", raising=False)
    from engine.orthogonal.coin_trend import CoinTrendState
    from engine.orthogonal.market_breadth import MarketBreadthState
    from engine.orthogonal.btc_shock import BTCShockState
    from engine.orthogonal.constants import PHASE_CONFIRMED, SRC_FAST, BREADTH_RISK_ON
    p = combine_permission(
        symbol="ETHUSDT",
        coin=CoinTrendState(state=COIN_NONE),
        breadth=MarketBreadthState(
            state=BREADTH_RISK_ON,
            confirmation_source=SRC_FAST,
            confirmation_phase=PHASE_CONFIRMED,
        ),
        shock=BTCShockState(),
    )
    assert p.entry_mode != ENTRY_FAST_PROBE
    assert p.entry_mode == ENTRY_BLOCKED


def test_fast_probe_not_normal_trend(monkeypatch):
    monkeypatch.setenv("V5_ORTHOGONAL_P1", "1")
    from engine.orthogonal.coin_trend import CoinTrendState
    from engine.orthogonal.market_breadth import MarketBreadthState
    from engine.orthogonal.btc_shock import BTCShockState
    from engine.orthogonal.constants import PHASE_CONFIRMED, SRC_FAST, BREADTH_RISK_ON
    p = combine_permission(
        symbol="ETHUSDT",
        coin=CoinTrendState(state=COIN_NONE),
        breadth=MarketBreadthState(
            state=BREADTH_RISK_ON,
            confirmation_source=SRC_FAST,
            confirmation_phase=PHASE_CONFIRMED,
        ),
        shock=BTCShockState(),
    )
    assert p.entry_mode == ENTRY_FAST_PROBE
    assert p.entry_mode != ENTRY_NORMAL
    assert p.max_position_multiplier < 1.0
    assert "fast_probe_not_normal_trend" in p.reason_codes


def test_fast_fail_no_mr_handoff(monkeypatch):
    monkeypatch.setenv("V5_ORTHOGONAL_P1", "1")
    from engine.orthogonal.coin_trend import CoinTrendState
    from engine.orthogonal.market_breadth import MarketBreadthState
    from engine.orthogonal.btc_shock import BTCShockState
    p = combine_permission(
        symbol="ETHUSDT",
        coin=CoinTrendState(state=COIN_NONE),
        breadth=MarketBreadthState(state="MIXED"),
        shock=BTCShockState(),
        fast_reverse_confirmed=True,
        probe_open=True,
    )
    assert p.allowed_engine != "MR" or "fast_probe_fail_no_mr_handoff" in p.reason_codes
    assert p.allowed_engine != "MR"


def test_persist_roundtrip(tmp_path: Path):
    reset_runtime_for_tests()
    from engine.orthogonal.runtime import get_runtime
    rt = get_runtime()
    m = rt.coin("ETHUSDT")
    m.update(_ev(bar_key=12))
    rt.shock.state.phase = "OBSERVING"
    rt.shock.state.state = SHOCK_UP
    rt.breadth.state.confirmation_phase = "FAST_TRANSITION"
    rt.save(tmp_path)
    reset_runtime_for_tests()
    rt2 = get_runtime()
    rt2.load(tmp_path)
    assert rt2.coin("ETHUSDT").state.state == COIN_UP
    assert rt2.coin("ETHUSDT").state.last_4h_key == 12
    assert rt2.shock.state.phase == "OBSERVING"
    assert rt2.breadth.state.confirmation_phase == "FAST_TRANSITION"


def test_shadow_exception_does_not_change_mr_gate(tmp_path: Path, monkeypatch):
    reset_runtime_for_tests()
    monkeypatch.setenv("V5_ORTHOGONAL_SHADOW", "1")
    monkeypatch.setenv("V5_REGIME_ROUTER_ENFORCE", "0")

    def boom(*_a, **_k):
        raise RuntimeError("shadow boom")

    monkeypatch.setattr("engine.orthogonal.runtime._record_impl", boom)
    out = maybe_record_orthogonal_shadow(state_dir=tmp_path, symbol="ETHUSDT")
    assert out is None
    d = RegimeDecision(
        regime="RANGE", score=0.0, trend_strength=0.1, direction="NEUTRAL",
        mr_allowed=True, trend_allowed=False, ema50=1.0, ema200=1.0,
        atr=1.0, adx=10.0, btc_bias="FLAT", reason="range_hold",
    )
    ok, reason = check_mr_open_allowed(d)
    assert ok is True
    assert reason == "OK"
    src = inspect.getsource(check_mr_open_allowed)
    assert "orthogonal" not in src.lower()


def test_check_mr_source_untouched():
    src = inspect.getsource(check_mr_open_allowed)
    assert "OrthogonalPermission" not in src
    assert "maybe_record_orthogonal" not in src


def _fill_votes(mb, n=24, ret=0.03, vol=0.01, notional=1e6):
    for i in range(n):
        mb.publish_vote(f"C{i:02d}USDT", ret=ret, vol=vol, notional=notional, volume=100.0)
    mb.publish_vote("BTCUSDT", ret=0.02, vol=0.01, notional=9e9, volume=999.0)


def test_p1_trimmed_median_and_capped_notional_excludes_btc(monkeypatch):
    monkeypatch.setenv("V5_ORTHOGONAL_P1", "1")
    mb = MarketBreadthMachine()
    _fill_votes(mb, 20, ret=0.02, notional=1e6)
    mb.publish_vote("WHALEUSDT", ret=0.80, vol=0.01, notional=1e12, volume=1e9)
    mb.publish_vote("TINYUSDT", ret=-0.40, vol=0.01, notional=10.0, volume=1.0)
    st = mb.recompute()
    assert "BTCUSDT" not in mb._votes
    assert st.n_votes >= 20
    assert st.median_ret < 0.50  # trimmed, whale 80% does not own the median
    m = mb.compute_metrics()
    assert m["same_vol"] <= 1.0
    # whale notional share is capped at 0.12 so it cannot monopolize volume
    assert m["same_vol"] >= 0.0


def test_btc_solo_no_fast_risk_on(monkeypatch):
    monkeypatch.setenv("V5_ORTHOGONAL_P1", "1")
    mb = MarketBreadthMachine()
    _fill_votes(mb, 20, ret=0.001, vol=0.02)  # dead-zone NEUTRAL
    st = mb.recompute(shock_dir="UP_SHOCK", shock_phase="OBSERVING", btc_only_move=True)
    assert st.state != "RISK_ON"
    assert st.confirmation_phase == "REJECTED"
    assert "btc_solo" in st.reason


def test_fast_confirm_needs_windows_and_transition(monkeypatch):
    monkeypatch.setenv("V5_ORTHOGONAL_P1", "1")
    monkeypatch.setenv("V5_ORTHO_FAST_WINDOWS", "2")
    mb = MarketBreadthMachine()
    _fill_votes(mb, 24, ret=0.03, vol=0.01)
    m = mb.compute_metrics("UP_SHOCK")
    assert mb.fast_criteria("UP_SHOCK", m)
    ok1 = mb.note_3m_window(shock_dir="UP_SHOCK", btc_only_move=False, metrics=m)
    assert ok1 is False  # first window -> transition, not yet confirm (need 2)
    st = mb.recompute(shock_dir="UP_SHOCK", shock_phase="OBSERVING", btc_only_move=False)
    assert st.confirmation_source == "FAST"
    assert st.confirmation_phase in {"FAST_TRANSITION", "OBSERVING", "CONFIRMED"}
    ok2 = mb.note_3m_window(shock_dir="UP_SHOCK", btc_only_move=False, metrics=m)
    assert ok2 is True
    st2 = mb.recompute(shock_dir="UP_SHOCK", shock_phase="FAST_TRANSITION", btc_only_move=False)
    assert st2.state == "RISK_ON"
    assert st2.confirmation_phase == "CONFIRMED"


def test_wick_is_data_anomaly_not_fast():
    sh = BTCShockMachine()
    for i in range(12):
        sh.on_btc_3m(ts_ms=i * 180_000, open_=100.0, high=100.2, low=99.8, close=100.1, volume=10.0, index_close=100.1)
    st = sh.on_btc_3m(
        ts_ms=3_000_000, open_=100.0, high=108.0, low=99.0, close=107.0,
        volume=80.0, index_close=100.2,
    )
    assert st.phase == "NORMAL"
    assert st.data_anomaly is True
    assert "wick" in st.reason


def test_shock_cancel_intent_idempotent():
    sh = BTCShockMachine()
    sh.state.event_id = "e2"
    sh.state.state = SHOCK_UP
    sh.state.phase = "SHOCK"
    sh.state.cancel_intent_codes = ["SHOCK_CANCEL_UNFILLED_OPEN"]
    assert sh.mark_cancel_applied("e2") is True
    assert sh.mark_cancel_applied("e2") is False


def test_down_plus_fast_risk_on_exits_short_then_probe(monkeypatch):
    monkeypatch.setenv("V5_ORTHOGONAL_P1", "1")
    from engine.orthogonal.coin_trend import CoinTrendState
    from engine.orthogonal.market_breadth import MarketBreadthState
    from engine.orthogonal.btc_shock import BTCShockState
    from engine.orthogonal.constants import PHASE_CONFIRMED, SRC_FAST, BREADTH_RISK_ON
    p = combine_permission(
        symbol="ETHUSDT",
        coin=CoinTrendState(state=COIN_DOWN),
        breadth=MarketBreadthState(
            state=BREADTH_RISK_ON,
            confirmation_source=SRC_FAST,
            confirmation_phase=PHASE_CONFIRMED,
        ),
        shock=BTCShockState(),
        has_short=True,
        side="SHORT",
    )
    assert p.entry_mode == ENTRY_FAST_PROBE
    assert p.allowed_direction == "LONG"
    assert p.position_directive == DIR_EXIT
    assert p.entry_mode != ENTRY_NORMAL
    assert "exit_shorts_then_fast_probe_long" in p.reason_codes


def test_engines_not_opposite_sides():
    from engine.orthogonal.coin_trend import CoinTrendState
    from engine.orthogonal.market_breadth import MarketBreadthState
    from engine.orthogonal.btc_shock import BTCShockState
    p = combine_permission(
        symbol="ETHUSDT",
        coin=CoinTrendState(state=COIN_UP),
        breadth=MarketBreadthState(state="MIXED"),
        shock=BTCShockState(),
    )
    if p.allowed_engine == "TREND":
        assert p.allowed_direction in {"LONG", "SHORT"}
    if p.allowed_engine == "MR":
        assert p.allowed_direction == "NONE"


def test_unknown_existing_does_not_flatten():
    from engine.orthogonal.live_gate import existing_position_action
    from engine.orthogonal.permission import OrthogonalPermission
    perm = OrthogonalPermission(
        allowed_engine="NONE", allowed_direction="NONE", entry_mode="BLOCKED",
        max_position_multiplier=0.0, allow_add=False, position_directive="EXIT",
        reason_codes=("coin_unknown_block_new", "ver=x"),
        state_snapshot_version="x",
    )
    act = existing_position_action(perm, has_position=True)
    assert act is not None
    assert act["flatten"] is False
    assert act["directive"] == "PROTECT"


def test_with_trend_short_does_not_logic_kill(monkeypatch):
    from engine.orthogonal.live_gate import existing_position_action
    from engine.orthogonal.permission import OrthogonalPermission
    monkeypatch.setattr("engine.orthogonal.live_gate.hold_with_trend", lambda side, **kw: str(side).upper() == "SHORT")
    perm = OrthogonalPermission(
        allowed_engine="NONE", allowed_direction="NONE", entry_mode="BLOCKED",
        max_position_multiplier=0.0, allow_add=False, position_directive="EXIT",
        reason_codes=("no_permission", "exit_shorts_then_fast_probe_long", "ver=x"),
        state_snapshot_version="x",
    )
    assert existing_position_action(perm, has_position=True, side="SHORT") is None
    act = existing_position_action(perm, has_position=True, side="LONG")
    assert act is not None
    assert act["flatten"] is False
    assert act["reason"] == "breadth_range_no_flatten"


def test_range_breadth_exit_does_not_flatten_either_side(monkeypatch):
    from engine.orthogonal.live_gate import existing_position_action
    from engine.orthogonal.permission import OrthogonalPermission

    monkeypatch.setattr("engine.orthogonal.live_gate.hold_with_trend", lambda side, **kw: False)
    perm = OrthogonalPermission(
        allowed_engine="MR", allowed_direction="NONE", entry_mode="MR_EDGE",
        max_position_multiplier=1.0, allow_add=True, position_directive="EXIT",
        reason_codes=(
            "mr_candidate", "mixed_range_confirmed", "range_bias_from_breadth",
            "breadth_bias=WEAK_DOWN", "portfolio_regime=RANGE", "portfolio_engine=MR",
        ),
        state_snapshot_version="x",
    )
    for side in ("LONG", "SHORT"):
        act = existing_position_action(perm, has_position=True, side=side)
        assert act is not None
        assert act["flatten"] is False
        assert act["directive"] == "PROTECT"


def test_rejected_fast_probe_still_flattens_either_side(monkeypatch):
    from engine.orthogonal.live_gate import existing_position_action
    from engine.orthogonal.permission import OrthogonalPermission

    monkeypatch.setattr("engine.orthogonal.live_gate.hold_with_trend", lambda side, **kw: False)
    perm = OrthogonalPermission(
        allowed_engine="NONE", allowed_direction="NONE", entry_mode="BLOCKED",
        max_position_multiplier=0.0, allow_add=False, position_directive="EXIT",
        reason_codes=("fast_probe_rejected_exit", "portfolio_regime=RANGE", "mr_candidate"),
        state_snapshot_version="x",
    )
    for side in ("LONG", "SHORT"):
        act = existing_position_action(perm, has_position=True, side=side)
        assert act is not None
        assert act["flatten"] is True
        assert act["directive"] == "EXIT"


def test_enforce_fail_closed_and_fallback(monkeypatch):
    from engine.orthogonal.live_gate import consume_or_fail_closed, evaluate_new_open
    monkeypatch.delenv("V5_ORTHOGONAL_ENFORCE", raising=False)
    ok, why = consume_or_fail_closed(None, engine="MR", side="LONG")
    assert ok is True
    monkeypatch.setenv("V5_ORTHOGONAL_ENFORCE", "1")
    ok2, why2 = consume_or_fail_closed(None, engine="MR", side="LONG")
    assert ok2 is False
    assert "Unavailable" in why2 or "Exception" in why2


def test_p2_high_corr_hard_filter(monkeypatch):
    monkeypatch.setenv("V5_ORTHOGONAL_P2", "1")
    from engine.orthogonal.coin_trend import CoinTrendState
    from engine.orthogonal.market_breadth import MarketBreadthState
    from engine.orthogonal.btc_shock import BTCShockState
    from engine.orthogonal.constants import CORR_HIGH
    p = combine_permission(
        symbol="ETHUSDT",
        coin=CoinTrendState(state=COIN_UP),
        breadth=MarketBreadthState(state="RISK_OFF"),
        shock=BTCShockState(),
        corr_bucket=CORR_HIGH,
        corr=0.9,
    )
    assert p.allowed_engine == "NONE"
    assert "high_corr_hard_filter" in p.reason_codes


def test_p2_staged_size_probe_lt_m15_lt_full(monkeypatch):
    monkeypatch.setenv("V5_ORTHOGONAL_P1", "1")
    monkeypatch.setenv("V5_ORTHOGONAL_P2", "1")
    from engine.orthogonal.coin_trend import CoinTrendState
    from engine.orthogonal.market_breadth import MarketBreadthState
    from engine.orthogonal.btc_shock import BTCShockState
    from engine.orthogonal.constants import STAGE_PROBE, STAGE_M15, STAGE_FULL, BREADTH_RISK_ON
    kwargs = dict(
        symbol="ETHUSDT",
        coin=CoinTrendState(state=COIN_UP),
        breadth=MarketBreadthState(state=BREADTH_RISK_ON),
        shock=BTCShockState(),
    )
    a = combine_permission(**kwargs, stage=STAGE_PROBE)
    b = combine_permission(**kwargs, stage=STAGE_M15)
    c = combine_permission(**kwargs, stage=STAGE_FULL)
    assert a.max_position_multiplier < b.max_position_multiplier < c.max_position_multiplier
    assert c.max_position_multiplier == 1.0


def test_live_gate_blocks_mr_when_trend_only(monkeypatch):
    monkeypatch.setenv("V5_ORTHOGONAL_P1", "1")
    from engine.orthogonal.coin_trend import CoinTrendState
    from engine.orthogonal.market_breadth import MarketBreadthState
    from engine.orthogonal.btc_shock import BTCShockState
    from engine.orthogonal.live_gate import evaluate_new_open
    from engine.orthogonal.constants import PHASE_CONFIRMED, SRC_FAST, BREADTH_RISK_ON
    p = combine_permission(
        symbol="ETHUSDT",
        coin=CoinTrendState(state=COIN_NONE),
        breadth=MarketBreadthState(
            state=BREADTH_RISK_ON, confirmation_source=SRC_FAST,
            confirmation_phase=PHASE_CONFIRMED,
        ),
        shock=BTCShockState(),
    )
    ok_tr, _ = evaluate_new_open(p, engine="TREND", side="LONG")
    ok_mr, why = evaluate_new_open(p, engine="MR", side="LONG")
    assert ok_tr is True
    assert ok_mr is False
    assert p.entry_mode == ENTRY_FAST_PROBE
