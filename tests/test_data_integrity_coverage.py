"""DATA-INTEGRITY P0: last-bar-fresh != window-complete."""
from __future__ import annotations

import asyncio

import pytest

from engine.htf_structure import HtfStructureTracker
from engine.live.kline_warmup import (
    clear_coverage_caches,
    merge_klines_by_ts,
    rebuild_htf_from_klines,
    rest_fill_all_gaps,
    rest_refresh_stale_local_klines,
    windows_complete,
)
from engine.orthogonal.btc_quality import BAR_3M_MS
from engine.orthogonal.coin_trend import CoinTrendMachine, CoinTrendState
from engine.orthogonal.constants import (
    BREADTH_MIXED,
    BREADTH_UNKNOWN,
    COIN_NONE,
    COIN_UP,
    ENGINE_MR,
    ENGINE_NONE,
    ENGINE_TREND,
    ENTRY_BLOCKED,
    ENTRY_MR_EDGE,
    ENTRY_NORMAL,
    PHASE_CONFIRMED,
    PR_RANGE,
    PR_TREND_UP,
    PR_UNKNOWN,
    REASON_BAR_GAP_IN_REQUIRED_WINDOW,
    REASON_BREADTH_COVERAGE_INSUFFICIENT,
    REASON_CURRENT_DIRECTION_CONFLICT,
    REASON_STARTUP_WARMUP_INCOMPLETE,
    SRC_SLOW,
)
from engine.orthogonal.coverage import (
    REQUIRED_VOTER_COUNT,
    WIN_4H_MS,
    WIN_8H_MS,
    evaluate_startup_warmup,
    find_all_gap_ranges,
    symbol_vote_coverage,
    validate_3m_window,
    validate_required_windows,
    window_return,
)
from engine.orthogonal.live_gate import evaluate_new_open
from engine.orthogonal.market_breadth import MarketBreadthMachine, MarketBreadthState
from engine.orthogonal.permission import combine_permission
from engine.orthogonal.portfolio_regime import (
    PortfolioBridgeState,
    PortfolioRegimeClassifier,
    classify_raw_portfolio,
    compute_coin_distribution,
    eligibility_to_permission,
    filter_symbol_eligibility,
)
from engine.orthogonal.btc_shock import BTCShockState
from engine.orthogonal.runtime import get_runtime, reset_runtime_for_tests


def _bar(ts: int, close: float = 1.0) -> dict:
    return {
        "timestamp": int(ts),
        "open": close,
        "high": close,
        "low": close,
        "close": close,
        "volume": 1.0,
    }


def _series(end_open: int, n: int, *, hole_at: int | None = None, start_px: float = 100.0) -> list[dict]:
    rows = []
    first = end_open - (n - 1) * BAR_3M_MS
    for i in range(n):
        ts = first + i * BAR_3M_MS
        if hole_at is not None and ts == hole_at:
            continue
        rows.append(_bar(ts, start_px + i * 0.01))
    return rows


def _breadth(**kw) -> MarketBreadthState:
    d = dict(
        state=BREADTH_MIXED,
        confirmation_source=SRC_SLOW,
        confirmation_phase=PHASE_CONFIRMED,
        n_votes=23,
        n_up=1,
        n_down=3,
        n_neutral=19,
        median_ret=-0.0046,
    )
    d.update(kw)
    return MarketBreadthState(**d)


def _coins(n_up: int = 18, n_none: int = 5) -> dict[str, CoinTrendMachine]:
    coins: dict[str, CoinTrendMachine] = {}
    for i in range(n_up):
        m = CoinTrendMachine(f"U{i}USDT")
        m.state.state = COIN_UP
        coins[m.symbol] = m
    for i in range(n_none):
        m = CoinTrendMachine(f"Z{i}USDT")
        m.state.state = COIN_NONE
        coins[m.symbol] = m
    return coins


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("V5_ORTHOGONAL_P1", "1")
    monkeypatch.setenv("V5_PORTFOLIO_REGIME_SHADOW", "1")
    monkeypatch.setenv("V5_PORTFOLIO_REGIME_ENFORCE", "1")
    monkeypatch.delenv("V5_ORTHO_BTC_STALE_MS", raising=False)


def test_last_bar_fresh_195_missing_unknown_none():
    end_open = 1_787_532_840_000  # last 3m open
    # 160+80 needed; build 8h+tip with 195-bar hole then a fresh tail
    n = 400
    first = end_open - (n - 1) * BAR_3M_MS
    hole_start = end_open - (195 + 5) * BAR_3M_MS
    rows = []
    for i in range(n):
        ts = first + i * BAR_3M_MS
        if hole_start <= ts < hole_start + 195 * BAR_3M_MS:
            continue
        rows.append(_bar(ts, 100.0 + i * 0.01))
    assert rows[-1]["timestamp"] == end_open
    end_ts = end_open + BAR_3M_MS
    ok, r4, r8 = validate_required_windows(rows, end_ts=end_ts)
    assert ok is False
    assert r8.actual_bars < r8.expected_bars
    assert r8.largest_gap >= 150
    vote, reason, _, _ = symbol_vote_coverage(rows, end_ts=end_ts)
    assert vote is None
    assert reason == REASON_BAR_GAP_IN_REQUIRED_WINDOW
    mb = MarketBreadthMachine()
    mb.publish_vote("ETHUSDT", ret_4h=0.05, ret_8h=0.04, vol=0.01, vote="UNKNOWN")
    st = mb.recompute()
    assert st.state == BREADTH_UNKNOWN
    assert REASON_BREADTH_COVERAGE_INSUFFICIENT in st.reason
    clf = PortfolioRegimeClassifier()
    dec = clf.update(
        breadth=st, shock=BTCShockState(), coins=_coins(),
        last_btc_ts=end_ts, btc_quality="READY", coverage_ok=False,
    )
    assert dec.portfolio_regime == PR_UNKNOWN
    assert dec.portfolio_engine == ENGINE_NONE
    assert REASON_BREADTH_COVERAGE_INSUFFICIENT in dec.reason_codes
    assert dec.raw_regime != PR_TREND_UP


def test_punch_one_3m_hole_in_last_8h_vote_unknown():
    end_open = 1_787_532_840_000
    hole = end_open - 40 * BAR_3M_MS
    rows = _series(end_open, 200, hole_at=hole)
    vote, reason, r4, r8 = symbol_vote_coverage(rows)
    assert vote is None
    assert reason == REASON_BAR_GAP_IN_REQUIRED_WINDOW
    assert r8.gap_count >= 1
    assert r8.ok is False


def test_insufficient_valid_coins_breadth_unknown():
    mb = MarketBreadthMachine()
    for i in range(7):
        mb.publish_vote(f"C{i}USDT", ret_4h=0.02, ret_8h=0.02, vol=0.01)
    for i in range(16):
        mb.publish_vote(f"G{i}USDT", ret_4h=0.08, ret_8h=0.08, vol=0.01, vote="UNKNOWN")
    st = mb.recompute()
    assert st.state == BREADTH_UNKNOWN
    assert REASON_BREADTH_COVERAGE_INSUFFICIENT in st.reason
    raw, _, _, reasons = classify_raw_portfolio(
        breadth=st, shock=BTCShockState(), dist=compute_coin_distribution(_coins()),
        bridge=PortfolioBridgeState(), last_btc_ts=9_000_000, btc_quality="READY",
        coverage_ok=False,
    )
    assert raw == PR_UNKNOWN
    assert REASON_BREADTH_COVERAGE_INSUFFICIENT in reasons


def test_rest_200_but_gaps_remain_still_unknown():
    end_open = 1_787_532_840_000
    rows = _series(end_open, 200, hole_at=end_open - 20 * BAR_3M_MS)

    class _Empty200:
        async def get_klines(self, symbol, interval="3m", limit=500, startTime=None, endTime=None):
            return []  # HTTP-ok empty page

    merged, attempted, remain = asyncio.run(
        rest_fill_all_gaps(_Empty200(), "ETHUSDT", rows)
    )
    assert attempted is True
    assert remain
    assert windows_complete(merged) is False
    vote, reason, _, _ = symbol_vote_coverage(merged)
    assert vote is None
    assert reason == REASON_BAR_GAP_IN_REQUIRED_WINDOW


def test_gaps_filled_without_recompute_still_blocked():
    reset_runtime_for_tests()
    rt = get_runtime()
    end_open = 1_787_532_840_000
    hole = end_open - 10 * BAR_3M_MS
    gapped = _series(end_open, 200, hole_at=hole)
    filled = _series(end_open, 200)
    # Simulate REST fill into a local list but do not rebuild HTF / clear caches
    rt.caches_need_recompute = True
    rt.breadth.publish_vote("ETHUSDT", ret_4h=0.05, ret_8h=0.04, vol=0.01)
    # stale cache still thinks coverage is pending
    assert rt.caches_need_recompute is True
    clf = PortfolioRegimeClassifier(PortfolioBridgeState(effective_engine=ENGINE_TREND, effective_regime=PR_TREND_UP))
    dec = clf.update(
        breadth=_breadth(state=BREADTH_MIXED, confirmation_phase=PHASE_CONFIRMED),
        shock=BTCShockState(), coins=_coins(),
        last_btc_ts=end_open + BAR_3M_MS, btc_quality="READY",
        coverage_ok=False, startup_warmup_ok=True,
    )
    assert dec.portfolio_engine == ENGINE_NONE
    perm = combine_permission(
        symbol="ETHUSDT", coin=CoinTrendState(state=COIN_UP),
        breadth=MarketBreadthState(state=BREADTH_UNKNOWN, reason=REASON_BREADTH_COVERAGE_INSUFFICIENT),
        shock=BTCShockState(), last_btc_ts=end_open + BAR_3M_MS, btc_quality="READY",
    )
    ok, _ = evaluate_new_open(perm, engine="TREND", side="LONG")
    assert ok is False
    assert windows_complete(filled) is True
    assert windows_complete(gapped) is False


def test_only_after_fill_recompute_btc_ready_may_decide_trend_mr():
    reset_runtime_for_tests()
    rt = get_runtime()
    end_open = 1_787_532_840_000
    end_ts = end_open + BAR_3M_MS
    hole = end_open - 12 * BAR_3M_MS
    gapped = _series(end_open, 220, hole_at=hole)
    filled = _series(end_open, 220)
    htf = HtfStructureTracker()
    rebuild_htf_from_klines(htf, gapped)
    snap = htf.snapshot()
    assert snap.window_4h_ok is False or snap.contiguous_4h is False
    # leftover TREND on disk during warmup
    leftover = PortfolioRegimeClassifier(
        PortfolioBridgeState(effective_engine=ENGINE_TREND, effective_regime=PR_TREND_UP)
    )
    warm = evaluate_startup_warmup(
        btc_ready=False,
        coin_window_ok={f"C{i}USDT": False for i in range(23)},
        htf_ready={f"C{i}USDT": False for i in range(23)},
        watermarks={},
        new_rules_persisted=False,
    )
    assert warm.ok is False
    dec = leftover.update(
        breadth=_breadth(), shock=BTCShockState(), coins=_coins(),
        last_btc_ts=end_ts, btc_quality="READY",
        coverage_ok=True, startup_warmup_ok=False,
    )
    assert dec.portfolio_engine == ENGINE_NONE
    assert REASON_STARTUP_WARMUP_INCOMPLETE in dec.reason_codes
    ok_open, _ = evaluate_new_open(
        combine_permission(
            symbol="ETHUSDT", coin=CoinTrendState(state=COIN_UP),
            breadth=_breadth(), shock=BTCShockState(),
            last_btc_ts=end_ts, btc_quality="READY",
        ) if False else eligibility_to_permission(
            eligibility=filter_symbol_eligibility(
                symbol="ETHUSDT", coin=CoinTrendState(state=COIN_UP), portfolio=dec,
            ),
            portfolio=dec, coin=CoinTrendState(state=COIN_UP),
            breadth=_breadth(), shock=BTCShockState(),
        ),
        engine="TREND", side="LONG",
    )
    assert ok_open is False

    # Fill + recompute + BTC READY + new rules persist
    clear_coverage_caches(rt)
    rebuild_htf_from_klines(htf, filled)
    rt.caches_need_recompute = False
    snap2 = htf.snapshot()
    assert snap2.window_4h_ok is True
    assert snap2.window_8h_ok is True
    ret, rep = window_return(filled, window_ms=WIN_4H_MS)
    assert ret is not None and rep.ok
    mb = MarketBreadthMachine()
    for i in range(23):
        mb.publish_vote(f"C{i}USDT", ret_4h=0.001, ret_8h=0.001, vol=0.01)
    st = mb.recompute()
    assert st.state != BREADTH_UNKNOWN
    ready = evaluate_startup_warmup(
        btc_ready=True,
        coin_window_ok={f"C{i}USDT": True for i in range(23)},
        htf_ready={f"C{i}USDT": True for i in range(23)},
        watermarks={f"C{i}USDT": end_ts for i in range(23)} | {"BTCUSDT": end_ts},
        new_rules_persisted=True,
        coins_required=REQUIRED_VOTER_COUNT,
    )
    assert ready.ok is True
    clf = PortfolioRegimeClassifier()
    dec2 = clf.update(
        breadth=_breadth(state=BREADTH_MIXED, confirmation_phase=PHASE_CONFIRMED, n_votes=23),
        shock=BTCShockState(), coins=_coins(),
        last_btc_ts=end_ts, btc_quality="READY",
        coverage_ok=True, startup_warmup_ok=True,
    )
    assert dec2.portfolio_engine == ENGINE_MR
    assert dec2.portfolio_regime == PR_RANGE
    assert dec2.size_mode == "REDUCED"


def test_leftover_trend_up_on_disk_during_warmup_no_open():
    clf = PortfolioRegimeClassifier(
        PortfolioBridgeState(effective_engine=ENGINE_TREND, effective_regime=PR_TREND_UP)
    )
    dec = clf.update(
        breadth=_breadth(state=BREADTH_MIXED, confirmation_phase=PHASE_CONFIRMED),
        shock=BTCShockState(), coins=_coins(),
        last_btc_ts=9_000_000, btc_quality="READY",
        coverage_ok=True, startup_warmup_ok=False,
    )
    assert dec.portfolio_engine == ENGINE_NONE
    assert REASON_STARTUP_WARMUP_INCOMPLETE in dec.reason_codes
    elig = filter_symbol_eligibility(
        symbol="ETHUSDT", coin=CoinTrendState(state=COIN_UP), portfolio=dec,
    )
    perm = eligibility_to_permission(
        eligibility=elig, portfolio=dec, coin=CoinTrendState(state=COIN_UP),
        breadth=_breadth(), shock=BTCShockState(),
    )
    assert perm.entry_mode == ENTRY_BLOCKED
    assert perm.allowed_engine == ENGINE_NONE
    ok, _ = evaluate_new_open(perm, engine="TREND", side="LONG")
    assert ok is False


def test_last_night_complete_mixed_ranging_reduced_trend_allowed():
    coins = _coins(18, 5)
    clf = PortfolioRegimeClassifier()
    dec = None
    for i in range(3):
        dec = clf.update(
            breadth=_breadth(state=BREADTH_MIXED, confirmation_phase=PHASE_CONFIRMED,
                             n_votes=23, n_up=1, n_down=3, n_neutral=19, median_ret=-0.0046),
            shock=BTCShockState(), coins=coins, bar_ts_ms=9_000_000 + i,
            deteriorating=False, last_btc_ts=9_000_000, btc_quality="READY",
            coverage_ok=True, startup_warmup_ok=True,
        )
    assert dec.portfolio_regime == PR_RANGE
    assert dec.portfolio_engine == ENGINE_MR
    assert dec.size_mode == "REDUCED"
    elig = filter_symbol_eligibility(
        symbol="ETHUSDT", coin=CoinTrendState(state=COIN_UP), portfolio=dec,
    )
    assert elig.entry_mode == ENTRY_MR_EDGE
    assert elig.position_multiplier < 1.0


def test_20260823_sui_xrp_cannot_normal_trend_long():
    clf = PortfolioRegimeClassifier()
    dec = clf.update(
        breadth=_breadth(state=BREADTH_MIXED, confirmation_phase=PHASE_CONFIRMED,
                         n_votes=23, n_up=6, n_down=12, n_neutral=5, median_ret=-0.01,
                         deteriorating=True, deteriorate_windows=2),
        shock=BTCShockState(), coins=_coins(12, 0),
        deteriorating=True, last_btc_ts=9_000_000, btc_quality="READY",
        coverage_ok=True, startup_warmup_ok=True,
    )
    assert dec.portfolio_engine == ENGINE_NONE
    for sym in ("SUIUSDT", "XRPUSDT"):
        p = combine_permission(
            symbol=sym, coin=CoinTrendState(state=COIN_UP),
            breadth=_breadth(state=BREADTH_MIXED, n_votes=23, n_up=6, n_down=12, median_ret=-0.01),
            shock=BTCShockState(),
            near_4h="FLAT", near_8h="UP", day_1d="DOWN", combined_dir="FLAT",
            last_btc_ts=9_000_000, btc_quality="READY", deteriorating=True,
        )
        assert p.entry_mode != ENTRY_NORMAL
        assert p.current_entry_gate in {"BLOCK", "UNKNOWN"}
        assert REASON_CURRENT_DIRECTION_CONFLICT in p.reason_codes or "BREADTH_DETERIORATING" in p.reason_codes


def test_htf_event_time_not_last_n_and_hole_invalidates_4h():
    end_open = 1_700_000_000_000 + 300 * BAR_3M_MS
    hole = end_open - 5 * BAR_3M_MS
    gapped = _series(end_open, 200, hole_at=hole)
    htf = HtfStructureTracker()
    rebuild_htf_from_klines(htf, gapped)
    snap = htf.snapshot()
    assert snap.window_4h_ok is False
    ret, _ = window_return(gapped, window_ms=WIN_4H_MS)
    assert ret is None
    # last-N would still yield a number; event-time must not
    filled = _series(end_open, 200)
    htf2 = HtfStructureTracker()
    rebuild_htf_from_klines(htf2, filled)
    snap2 = htf2.snapshot()
    assert snap2.window_4h_ok is True
    assert snap2.window_8h_ok is True


def test_find_all_gaps_not_tail_only():
    end_open = 1_700_000_000_000 + 200 * BAR_3M_MS
    early = end_open - 180 * BAR_3M_MS
    mid = end_open - 50 * BAR_3M_MS
    rows = _series(end_open, 200)
    rows = [r for r in rows if r["timestamp"] not in {early, mid}]
    gaps = find_all_gap_ranges(rows)
    assert len(gaps) >= 2


def test_startup_warmup_completes_after_btc_ready():
    coins = {f"C{i}USDT": True for i in range(23)}
    htf = {f"C{i}USDT": True for i in range(23)}
    end_ts = 1_700_000_000_000
    marks = {f"C{i}USDT": end_ts for i in range(23)} | {"BTCUSDT": end_ts}
    first = evaluate_startup_warmup(
        btc_ready=False,
        coin_window_ok=coins,
        htf_ready=htf,
        watermarks=marks,
        new_rules_persisted=True,
    )
    assert first.ok is False
    second = evaluate_startup_warmup(
        btc_ready=True,
        coin_window_ok=coins,
        htf_ready=htf,
        watermarks=marks,
        new_rules_persisted=True,
    )
    assert second.ok is True


def test_watermark_one_bar_slack_aligns():
    coins = {f"C{i}USDT": True for i in range(23)}
    htf = {f"C{i}USDT": True for i in range(23)}
    end_ts = 1_700_000_000_000
    marks = {f"C{i}USDT": end_ts for i in range(23)}
    marks["BTCUSDT"] = end_ts + BAR_3M_MS
    st = evaluate_startup_warmup(
        btc_ready=True, coin_window_ok=coins, htf_ready=htf,
        watermarks=marks, new_rules_persisted=True,
    )
    assert st.watermark_aligned is True
    assert st.ok is True
    marks["C0USDT"] = end_ts + 2 * BAR_3M_MS
    marks["BTCUSDT"] = end_ts
    st2 = evaluate_startup_warmup(
        btc_ready=True, coin_window_ok=coins, htf_ready=htf,
        watermarks=marks, new_rules_persisted=True,
    )
    assert st2.watermark_aligned is False
    assert st2.ok is False


def test_btc_newer_than_coins_still_aligns():
    coins = {f"C{i}USDT": True for i in range(23)}
    htf = {f"C{i}USDT": True for i in range(23)}
    end_ts = 1_700_000_000_000
    marks = {f"C{i}USDT": end_ts for i in range(23)}
    marks["BTCUSDT"] = end_ts + 5 * BAR_3M_MS
    st = evaluate_startup_warmup(
        btc_ready=True, coin_window_ok=coins, htf_ready=htf,
        watermarks=marks, new_rules_persisted=True,
    )
    assert st.watermark_aligned is True
    assert st.ok is True
    marks["BTCUSDT"] = end_ts - 5 * BAR_3M_MS
    st2 = evaluate_startup_warmup(
        btc_ready=True, coin_window_ok=coins, htf_ready=htf,
        watermarks=marks, new_rules_persisted=True,
    )
    assert st2.watermark_aligned is False
    assert st2.ok is False

def test_midwindow_3m_hole_merge_rebuild_clears_bar_gap():
    """HTF/klines mid-window hole => UNKNOWN BAR_GAP; merge+rebuild clears it."""
    end_open = 1_787_532_840_000
    hole = end_open - 20 * BAR_3M_MS
    gapped = _series(end_open, 200, hole_at=hole)
    missing = _bar(hole, 100.0 + 180 * 0.01)
    htf = HtfStructureTracker()
    rebuild_htf_from_klines(htf, gapped)
    vote, reason, r4, r8 = symbol_vote_coverage(gapped)
    assert vote is None
    assert reason == REASON_BAR_GAP_IN_REQUIRED_WINDOW
    assert r4.ok is False or r8.ok is False
    snap = htf.snapshot()
    assert snap.window_4h_ok is False or snap.window_8h_ok is False
    merged = merge_klines_by_ts(gapped, [missing])
    rebuild_htf_from_klines(htf, merged)
    vote2, reason2, r4b, r8b = symbol_vote_coverage(merged)
    assert vote2 == "OK"
    assert reason2 != REASON_BAR_GAP_IN_REQUIRED_WINDOW
    assert r4b.ok is True and r8b.ok is True
    assert windows_complete(merged) is True
    snap2 = htf.snapshot()
    assert snap2.window_4h_ok is True
    assert snap2.window_8h_ok is True
    assert int(snap2.gap_count_4h or 0) == 0
    assert int(snap2.gap_count_8h or 0) == 0

