"""P0 accident-fix 20260823 — must fail today's accident."""
from __future__ import annotations

import inspect

from engine.orthogonal.btc_quality import evaluate_btc_quality
from engine.orthogonal.btc_shock import BTCShockState
from engine.orthogonal.coin_trend import CoinTrendEvidence, CoinTrendMachine, CoinTrendState
from engine.orthogonal.constants import (
    BREADTH_MIXED,
    BREADTH_RISK_OFF,
    BREADTH_RISK_ON,
    COIN_DOWN,
    COIN_UP,
    ENGINE_MR,
    ENGINE_NONE,
    ENGINE_TREND,
    ENTRY_BLOCKED,
    ENTRY_FAST_PROBE,
    ENTRY_NORMAL,
    GATE_BLOCK,
    GATE_UNKNOWN,
    ORIGIN_LEGACY,
    REASON_BREADTH_DETERIORATING,
    REASON_BTC_DATA_UNKNOWN,
    REASON_CURRENT_DIRECTION_CONFLICT,
    REASON_POSITION_PROVENANCE_UNKNOWN,
    sanitize_coin_reason,
)
from engine.orthogonal.live_gate import consume_or_fail_closed, evaluate_new_open, existing_position_action
from engine.orthogonal.market_breadth import MarketBreadthMachine, MarketBreadthState
from engine.orthogonal.permission import OrthogonalPermission, combine_permission
from engine.orthogonal.portfolio_regime import (
    PortfolioBridgeState,
    PortfolioRegimeClassifier,
    classify_raw_portfolio,
    compute_coin_distribution,
)
from engine.orthogonal.position_provenance import ProvenanceBook, tags_present


def _perm(**kw):
    d = dict(
        symbol="SUIUSDT",
        coin=CoinTrendState(state=COIN_UP),
        breadth=MarketBreadthState(state=BREADTH_RISK_ON),
        shock=BTCShockState(),
    )
    d.update(kw)
    return combine_permission(**d)


def test_last_btc_ts_zero_blocks_all_new_opens_including_mr():
    p = _perm(last_btc_ts=0, coin=CoinTrendState(state=COIN_UP), breadth=MarketBreadthState(state=BREADTH_MIXED))
    assert p.current_entry_gate == GATE_UNKNOWN
    assert p.allowed_engine == ENGINE_NONE
    assert p.entry_mode == ENTRY_BLOCKED
    assert REASON_BTC_DATA_UNKNOWN in p.reason_codes
    assert p.position_directive == "PROTECT"
    ok_tr, _ = evaluate_new_open(p, engine="TREND", side="LONG")
    ok_mr, _ = evaluate_new_open(p, engine="MR", side="LONG")
    ok_pr, _ = evaluate_new_open(p, engine="TREND", side="LONG", is_add=True)
    assert ok_tr is False and ok_mr is False and ok_pr is False


def test_stale_btc_unknown_cannot_reuse_risk_on():
    q = evaluate_btc_quality(last_btc_ts=1_000_000, now_ms=1_000_000 + 400_000)
    assert q.quality == "STALE"
    p = _perm(
        last_btc_ts=1_000_000,
        now_ms=1_000_000 + 400_000,
        btc_quality="STALE",
        breadth=MarketBreadthState(state=BREADTH_RISK_ON),
        coin=CoinTrendState(state=COIN_UP),
    )
    assert p.current_entry_gate == GATE_UNKNOWN
    assert p.allowed_engine == ENGINE_NONE
    assert p.entry_mode == ENTRY_BLOCKED
    assert REASON_BTC_DATA_UNKNOWN in p.reason_codes


def test_72h_up_near_breadth_weak_no_trend_long():
    mb = MarketBreadthMachine()
    for i in range(24):
        mb.publish_vote(
            f"C{i:02d}USDT",
            ret_4h=-0.03,
            ret_8h=-0.02,
            ret_72h=0.20,
            vol=0.01,
            notional=1e6,
            volume=100.0,
        )
    st = mb.recompute()
    assert st.state != BREADTH_RISK_ON
    p = _perm(
        coin=CoinTrendState(state=COIN_UP),
        breadth=st,
        near_4h="DOWN",
        near_8h="DOWN",
        day_1d="UP",
        last_btc_ts=9_000_000,
        btc_quality="READY",
    )
    assert p.entry_mode != ENTRY_NORMAL
    assert p.allowed_engine != ENGINE_TREND or p.entry_mode == ENTRY_BLOCKED


def test_sui_8h_up_1d_down_flat_not_normal_trend():
    p = _perm(
        symbol="SUIUSDT",
        coin=CoinTrendState(state=COIN_UP),
        breadth=MarketBreadthState(state=BREADTH_MIXED),
        near_4h="UP",
        near_8h="UP",
        day_1d="DOWN",
        combined_dir="FLAT",
        last_btc_ts=9_000_000,
        btc_quality="READY",
    )
    assert p.entry_mode != ENTRY_NORMAL
    assert p.allowed_direction != "LONG" or p.entry_mode == ENTRY_BLOCKED
    assert p.current_entry_gate == GATE_BLOCK
    assert REASON_CURRENT_DIRECTION_CONFLICT in p.reason_codes


def test_sui_xrp_1509_snapshot_blocked_with_reason_codes():
    # 15:09-like: CoinTrend still UP, 8h up / 1d down / combined flat, breadth weakening.
    for sym in ("SUIUSDT", "XRPUSDT"):
        p = _perm(
            symbol=sym,
            coin=CoinTrendState(state=COIN_UP),
            breadth=MarketBreadthState(state=BREADTH_MIXED, n_votes=24, n_up=6, n_down=12, median_ret=-0.01),
            near_4h="FLAT",
            near_8h="UP",
            day_1d="DOWN",
            combined_dir="FLAT",
            last_btc_ts=9_000_000,
            btc_quality="READY",
            deteriorating=True,
        )
        assert p.entry_mode == ENTRY_BLOCKED
        assert p.current_entry_gate in {GATE_BLOCK, GATE_UNKNOWN}
        assert REASON_CURRENT_DIRECTION_CONFLICT in p.reason_codes or REASON_BREADTH_DETERIORATING in p.reason_codes


def test_two_window_deterioration_portfolio_none():
    mb = MarketBreadthMachine()
    for i in range(20):
        mb.publish_vote(f"C{i:02d}USDT", ret=0.04, vol=0.01, notional=1e6, volume=10.0)
    mb.recompute()
    mb.note_deterioration_window()
    for i in range(20):
        mb.publish_vote(f"C{i:02d}USDT", ret=0.01, vol=0.01, notional=1e6, volume=8.0)
    mb.recompute()
    mb.note_deterioration_window()
    for i in range(20):
        mb.publish_vote(f"C{i:02d}USDT", ret=-0.01, vol=0.01, notional=1e6, volume=5.0)
    mb.recompute()
    assert mb.note_deterioration_window() is True
    assert mb.state.deteriorating is True
    clf = PortfolioRegimeClassifier()
    coins = {}
    for i in range(8):
        m = CoinTrendMachine(f"S{i}USDT")
        m.state.state = COIN_UP
        coins[f"S{i}USDT"] = m
    dec = clf.update(
        breadth=MarketBreadthState(
            state=BREADTH_RISK_ON, confirmation_source="SLOW", confirmation_phase="CONFIRMED",
            n_votes=20, n_up=16, deteriorating=True, deteriorate_windows=2,
        ),
        shock=BTCShockState(),
        coins=coins,
        deteriorating=True,
        last_btc_ts=9_000_000,
        btc_quality="READY",
    )
    assert dec.portfolio_engine == ENGINE_NONE
    assert REASON_BREADTH_DETERIORATING in dec.reason_codes


def test_no_btc_shock_24_coin_dump_can_go_risk_off():
    mb = MarketBreadthMachine()
    for i in range(24):
        mb.publish_vote(f"C{i:02d}USDT", ret_4h=-0.04, ret_8h=-0.05, vol=0.01, notional=1e6, volume=10.0)
    st = mb.recompute(shock_dir="", shock_phase="NORMAL")
    assert st.state == BREADTH_RISK_OFF


def test_risk_off_without_down_consensus_no_auto_trend_short():
    p = _perm(
        coin=CoinTrendState(state=COIN_DOWN),
        breadth=MarketBreadthState(state=BREADTH_RISK_OFF, confirmation_phase="CONFIRMED"),
        down_trend_consensus=False,
        last_btc_ts=9_000_000,
        btc_quality="READY",
    )
    assert p.allowed_engine != ENGINE_TREND
    assert p.allowed_direction != "SHORT"
    assert "risk_off_no_auto_trend_short" in p.reason_codes or p.entry_mode == ENTRY_BLOCKED


def test_missing_origin_legacy_unknown_protect():
    book = ProvenanceBook()
    lot = book.restore("AAVEUSDT", {})
    assert lot.origin_engine == ORIGIN_LEGACY
    assert lot.missing is True
    assert lot.reason == REASON_POSITION_PROVENANCE_UNKNOWN
    perm = OrthogonalPermission(
        allowed_engine=ENGINE_NONE, allowed_direction="NONE", entry_mode=ENTRY_BLOCKED,
        max_position_multiplier=0.0, allow_add=False, position_directive="EXIT",
        reason_codes=(REASON_POSITION_PROVENANCE_UNKNOWN,),
        state_snapshot_version="x",
        current_entry_gate=GATE_BLOCK,
    )
    act = existing_position_action(perm, has_position=True)
    assert act is not None
    assert act["flatten"] is False
    assert act["directive"] == "PROTECT"


def test_adopt_keeps_ledger_tags():
    book = ProvenanceBook()
    tags = {
        "origin_engine": "TREND",
        "entry_mode_at_open": "NORMAL_TREND",
        "entry_direction": "LONG",
        "permission_snapshot_id": "snap-aave",
        "strategy_version": "v-test",
    }
    assert tags_present(tags)
    lot = book.restore("ENAUSDT", tags)
    assert lot.origin_engine == "TREND"
    assert lot.entry_mode_at_open == "NORMAL_TREND"
    assert lot.permission_snapshot_id == "snap-aave"
    # never re-infer
    lot2 = book.restore("ENAUSDT", {"origin_engine": "MR", "entry_mode": "MR_EDGE"})
    assert lot2.origin_engine == "TREND"
    assert lot2.entry_mode_at_open == "NORMAL_TREND"


def test_fast_probe_fail_exits_not_mr(monkeypatch):
    monkeypatch.setenv("V5_ORTHOGONAL_P1", "1")
    p = combine_permission(
        symbol="ETHUSDT",
        coin=CoinTrendState(state="NONE"),
        breadth=MarketBreadthState(state=BREADTH_MIXED),
        shock=BTCShockState(),
        probe_open=True,
        fast_reverse_confirmed=True,
        last_btc_ts=9_000_000,
        btc_quality="READY",
    )
    assert p.allowed_engine != "MR"
    assert p.position_directive == "EXIT" or "fast_probe_fail_no_mr_handoff" in p.reason_codes


def test_adx_still_must_not_change_cointrend():
    m = CoinTrendMachine("SUIUSDT")
    ev = CoinTrendEvidence(
        symbol="SUIUSDT", bar_key=10, n_4h=10, structure="HHHL",
        ema50=110.0, ema200=100.0, ema_slope=1.0, atr=2.0, close=112.0,
        ret_72h=0.10, ret_48h=0.07, ret_24h=0.04, realized_vol=0.04,
    )
    st = m.update(ev)
    assert "adx" not in st.reason.lower()
    assert "adx" not in inspect.getsource(m.update).lower()
    assert "adx" not in sanitize_coin_reason("up;adx=9;ok").lower()


def test_enforce_applies_btc_unknown_block(monkeypatch):
    monkeypatch.setenv("V5_ORTHOGONAL_ENFORCE", "1")
    from engine.engine_handover import EngineHandoverManager, HandoverSnapshot
    EngineHandoverManager.reset()
    EngineHandoverManager.get()._snap = HandoverSnapshot(facts_fresh=True, regime="RANGE")
    p = _perm(last_btc_ts=0)
    ok, why = consume_or_fail_closed(p, engine="MR", side="LONG")
    assert ok is False
    assert "BTC" in why or "BLOCKED" in why or "NONE" in why or "Unavailable" in why


def test_observer_quality_singleton_is_runtime():
    from engine.orthogonal.btc_quality import get_btc_quality
    from engine.orthogonal.runtime import get_runtime, reset_runtime_for_tests

    reset_runtime_for_tests()
    rt = get_runtime()
    q = get_btc_quality()
    assert rt.btc_quality is q
    q.state.last_btc_ts = 1_800_180_000
    assert int(rt.btc_quality.state.last_btc_ts) == 1_800_180_000


def test_feed_kline_updates_runtime_last_btc_ts_and_shock():
    from engine.live.btc_observer import feed_kline
    from engine.orthogonal.btc_quality import get_btc_quality
    from engine.orthogonal.runtime import get_runtime, reset_runtime_for_tests

    reset_runtime_for_tests()
    ts = 1_800_000_000_000
    assert ts % 180_000 == 0
    feed_kline({
        "timestamp": ts,
        "open": 100.0,
        "high": 101.0,
        "low": 99.0,
        "close": 100.5,
        "volume": 12.0,
    })
    rt = get_runtime()
    assert rt.btc_quality is get_btc_quality()
    last = int(rt.btc_quality.state.last_btc_ts or 0)
    assert last != 0
    q = rt.btc_quality.snapshot(now_ms=last)
    assert q.quality != "UNKNOWN" or q.reason != "last_btc_ts=0"
    assert q.quality == "READY"
    assert int(getattr(rt.shock, "_last_bar_ts", 0) or 0) == ts


def test_sui_xrp_snapshot_last_btc_ts_zero_still_blocked():
    for sym in ("SUIUSDT", "XRPUSDT"):
        p = _perm(
            symbol=sym,
            coin=CoinTrendState(state=COIN_UP),
            breadth=MarketBreadthState(state=BREADTH_MIXED, n_votes=24, n_up=6, n_down=12, median_ret=-0.01),
            near_4h="FLAT",
            near_8h="UP",
            day_1d="DOWN",
            combined_dir="FLAT",
            last_btc_ts=0,
            deteriorating=True,
        )
        assert p.current_entry_gate == GATE_UNKNOWN
        assert p.allowed_engine == ENGINE_NONE
        assert p.entry_mode == ENTRY_BLOCKED
        assert REASON_BTC_DATA_UNKNOWN in p.reason_codes
        ok_tr, _ = evaluate_new_open(p, engine="TREND", side="LONG")
        ok_mr, _ = evaluate_new_open(p, engine="MR", side="LONG")
        assert ok_tr is False and ok_mr is False


def test_mixed_aligned_coin_trend_gate_pass_not_conflict():
    p = _perm(
        coin=CoinTrendState(state=COIN_UP),
        breadth=MarketBreadthState(state=BREADTH_MIXED, confirmation_source="SLOW", confirmation_phase="CONFIRMED"),
        near_4h="UP",
        near_8h="UP",
        day_1d="UP",
        last_btc_ts=9_000_000,
        btc_quality="READY",
    )
    assert p.current_entry_gate == "PASS"
    assert REASON_CURRENT_DIRECTION_CONFLICT not in p.reason_codes
    assert p.entry_mode == ENTRY_NORMAL
    assert p.allowed_engine == ENGINE_TREND
    assert p.allowed_direction == "LONG"


def test_mixed_near_down_vs_coin_up_still_conflict():
    p = _perm(
        coin=CoinTrendState(state=COIN_UP),
        breadth=MarketBreadthState(state=BREADTH_MIXED),
        near_4h="DOWN",
        near_8h="DOWN",
        day_1d="UP",
        last_btc_ts=9_000_000,
        btc_quality="READY",
    )
    assert p.current_entry_gate == GATE_BLOCK
    assert REASON_CURRENT_DIRECTION_CONFLICT in p.reason_codes
    assert p.entry_mode == ENTRY_BLOCKED


def test_live_overnight_mixed_18up_classifier_weak_up_mr():
    """WEAK_BIAS_MR_HANDOVER_V1: MIXED 18-up is RANGE + WEAK_UP + MR, not TREND_UP."""
    coins = {}
    for i in range(18):
        m = CoinTrendMachine(f"U{i}USDT")
        m.state.state = COIN_UP
        coins[f"U{i}USDT"] = m
    for i in range(5):
        m = CoinTrendMachine(f"N{i}USDT")
        m.state.state = "NONE"
        coins[f"N{i}USDT"] = m
    clf = PortfolioRegimeClassifier()
    dec = None
    br = MarketBreadthState(
        state=BREADTH_MIXED, confirmation_source="SLOW", confirmation_phase="CONFIRMED",
        n_votes=23, n_up=1, n_down=3, n_neutral=19, median_ret=-0.0046,
    )
    for i in range(3):
        dec = clf.update(
            breadth=br,
            shock=BTCShockState(),
            coins=coins,
            bar_ts_ms=9_000_000 + i,
            deteriorating=False,
            last_btc_ts=9_000_000,
            btc_quality="READY",
        )
    assert dec.portfolio_regime == "RANGE"
    assert dec.portfolio_engine == ENGINE_MR
    assert dec.raw_regime == "RANGE"
    assert dec.directional_bias == "WEAK_UP"


def test_shock_observe_reject_does_not_kill_filled_probe(monkeypatch):
    monkeypatch.setenv("V5_ORTHOGONAL_P1", "1")
    p = combine_permission(
        symbol="ETHUSDT",
        coin=CoinTrendState(state="NONE"),
        breadth=MarketBreadthState(
            state=BREADTH_MIXED, confirmation_source="SLOW", confirmation_phase="CONFIRMED",
        ),
        shock=BTCShockState(state="NORMAL", phase="REJECTED", reason="observe_timeout_reject"),
        probe_open=True,
        last_btc_ts=9_000_000,
        btc_quality="READY",
    )
    assert p.position_directive != "EXIT"
    assert "fast_probe_rejected_exit" not in p.reason_codes


def test_fast_breadth_reject_still_exits_live_probe(monkeypatch):
    monkeypatch.setenv("V5_ORTHOGONAL_P1", "1")
    p = combine_permission(
        symbol="ETHUSDT",
        coin=CoinTrendState(state="NONE"),
        breadth=MarketBreadthState(
            state=BREADTH_MIXED, confirmation_source="FAST", confirmation_phase="REJECTED",
        ),
        shock=BTCShockState(),
        probe_open=True,
        last_btc_ts=9_000_000,
        btc_quality="READY",
    )
    assert p.position_directive == "EXIT"
    assert "fast_probe_rejected_exit" in p.reason_codes


def test_mr_lot_ignores_sticky_probe_flag():
    from engine.orthogonal.position_provenance import stamp_from_open
    from engine.orthogonal.runtime import OrthogonalRuntime, _live_probe_open, mark_probe

    rt = OrthogonalRuntime()
    rt.lots.put(stamp_from_open(
        symbol="LTC", origin_engine="MR", entry_mode="MR_EDGE", entry_direction="SHORT",
    ))
    mark_probe("LTCUSDT", True)

    class _T:
        _position = type("P", (), {"side": "SHORT", "entry_mode": "MR_EDGE"})()

    assert _live_probe_open(rt, "LTCUSDT", _T()) is False


def _mr_perm() -> OrthogonalPermission:
    return OrthogonalPermission(
        allowed_engine="MR",
        allowed_direction="NONE",
        entry_mode="MR_EDGE",
        max_position_multiplier=1.0,
        allow_add=True,
        position_directive="HOLD",
        reason_codes=("mr_candidate", "portfolio_engine=MR"),
        state_snapshot_version="x",
    )


def test_overlay_shock_flicker_does_not_flatten_even_if_probe_open(monkeypatch):
    monkeypatch.setenv("V5_ORTHOGONAL_P1", "1")
    from engine.orthogonal.runtime import _overlay_permission_directives

    out = _overlay_permission_directives(
        _mr_perm(),
        symbol="ETHUSDT",
        coin=CoinTrendState(state="NONE"),
        breadth=MarketBreadthState(
            state=BREADTH_MIXED, confirmation_source="SLOW", confirmation_phase="CONFIRMED",
        ),
        shock=BTCShockState(state="NORMAL", phase="REJECTED", reason="observe_timeout_reject"),
        book=None,
        side="LONG",
        classify_changed=False,
        structure_break=False,
        fast_reverse_confirmed=False,
        probe_open=True,
        corr_bucket="LOW",
        corr=0.2,
        stage="H1",
        has_long=True,
        has_short=False,
        bar_ts_ms=1,
    )
    assert out.position_directive != "EXIT"
    assert "fast_probe_rejected_exit" not in out.reason_codes


def test_overlay_fast_reject_still_exits_probe_on_range_mr(monkeypatch):
    monkeypatch.setenv("V5_ORTHOGONAL_P1", "1")
    from engine.orthogonal.runtime import _overlay_permission_directives

    out = _overlay_permission_directives(
        _mr_perm(),
        symbol="ETHUSDT",
        coin=CoinTrendState(state="NONE"),
        breadth=MarketBreadthState(
            state=BREADTH_MIXED, confirmation_source="FAST", confirmation_phase="REJECTED",
        ),
        shock=BTCShockState(),
        book=None,
        side="LONG",
        classify_changed=False,
        structure_break=False,
        fast_reverse_confirmed=False,
        probe_open=True,
        corr_bucket="LOW",
        corr=0.2,
        stage="H1",
        has_long=True,
        has_short=False,
        bar_ts_ms=1,
    )
    assert out.position_directive == "EXIT"
    assert "fast_probe_rejected_exit" in out.reason_codes


def test_classify_change_does_not_drop_fast_probe_exit(monkeypatch):
    monkeypatch.setenv("V5_ORTHOGONAL_P1", "1")
    from engine.orthogonal.runtime import _overlay_permission_directives

    p = combine_permission(
        symbol="ETHUSDT",
        coin=CoinTrendState(state="NONE"),
        breadth=MarketBreadthState(
            state=BREADTH_MIXED, confirmation_source="FAST", confirmation_phase="REJECTED",
        ),
        shock=BTCShockState(),
        probe_open=True,
        classify_changed=True,
        last_btc_ts=9_000_000,
        btc_quality="READY",
    )
    assert p.position_directive == "EXIT"
    assert "fast_probe_rejected_exit" in p.reason_codes

    out = _overlay_permission_directives(
        _mr_perm(),
        symbol="ETHUSDT",
        coin=CoinTrendState(state="NONE"),
        breadth=MarketBreadthState(
            state=BREADTH_MIXED, confirmation_source="FAST", confirmation_phase="REJECTED",
        ),
        shock=BTCShockState(),
        book=None,
        side="LONG",
        classify_changed=True,
        structure_break=False,
        fast_reverse_confirmed=False,
        probe_open=True,
        corr_bucket="LOW",
        corr=0.2,
        stage="H1",
        has_long=True,
        has_short=False,
        bar_ts_ms=1,
    )
    assert out.position_directive == "EXIT"
    assert "fast_probe_rejected_exit" in out.reason_codes


def test_book_drops_stale_probe_exit():
    from engine.orthogonal.position_directive import PositionDirectiveBook

    book = PositionDirectiveBook()
    book.tighten("ETHUSDT", "LONG", "EXIT", reason="mr_range_mixed;fast_probe_rejected_exit")
    assert book.get("ETHUSDT", "LONG").directive == "EXIT"
    book.load_persist(book.to_persist())
    assert book.get("ETHUSDT", "LONG").directive != "EXIT"

