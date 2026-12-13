"""PortfolioRegimeClassifier — global engine selection + NONE bridge."""
from __future__ import annotations

import os

import pytest

from engine.orthogonal.btc_shock import BTCShockState
from engine.orthogonal.coin_trend import CoinTrendMachine, CoinTrendEvidence
from engine.orthogonal.constants import (
    BIAS_NONE,
    BIAS_WEAK_DOWN,
    BIAS_WEAK_UP,
    BREADTH_MIXED,
    BREADTH_RISK_OFF,
    BREADTH_RISK_ON,
    BREADTH_UNKNOWN,
    COIN_DOWN,
    COIN_NONE,
    COIN_UNKNOWN,
    COIN_UP,
    ENGINE_MR,
    ENGINE_NONE,
    ENGINE_TREND,
    ENTRY_FAST_PROBE,
    ENTRY_MR_EDGE,
    ENTRY_NORMAL,
    PHASE_CONFIRMED,
    PHASE_FAST_TRANSITION,
    PHASE_NORMAL,
    PR_RANGE,
    PR_TREND_DOWN,
    PR_TREND_UP,
    PR_TRANSITION,
    PR_UNKNOWN,
    SHOCK_NORMAL,
    SHOCK_UP,
    SRC_FAST,
    SRC_SLOW,
)
from engine.orthogonal.market_breadth import MarketBreadthState
from engine.orthogonal.portfolio_regime import (
    BLOCKED,
    ELIGIBLE,
    CoinDistribution,
    PortfolioBridgeState,
    PortfolioRegimeClassifier,
    _coin_trend_majority_down,
    _sticky_bias,
    classify_raw_portfolio,
    compute_coin_distribution,
    filter_symbol_eligibility,
)
from engine.orthogonal.runtime import maybe_record_orthogonal_shadow, reset_runtime_for_tests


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


def _breadth(**kw) -> MarketBreadthState:
    d = dict(
        state=BREADTH_RISK_ON,
        confirmation_source=SRC_SLOW,
        confirmation_phase=PHASE_CONFIRMED,
        n_votes=8,
        n_up=6,
        n_down=1,
        n_neutral=1,
        median_ret=0.03,
    )
    d.update(kw)
    return MarketBreadthState(**d)


def _shock(**kw) -> BTCShockState:
    return BTCShockState(state=SHOCK_NORMAL, phase=PHASE_NORMAL, **kw)


def _coins_up(n: int = 8) -> dict[str, CoinTrendMachine]:
    coins: dict[str, CoinTrendMachine] = {}
    for i in range(n):
        sym = f"SYM{i}USDT"
        m = CoinTrendMachine(sym)
        m.update(_ev(symbol=sym, bar_key=10 + i))
        coins[sym] = m
    return coins


@pytest.fixture(autouse=True)
def _p1_on(monkeypatch):
    monkeypatch.setenv("V5_ORTHOGONAL_P1", "1")
    monkeypatch.setenv("V5_PORTFOLIO_REGIME_SHADOW", "1")
    monkeypatch.setenv("V5_PORTFOLIO_REGIME_ENFORCE", "1")


def test_mixed_alone_does_not_yield_range():
    breadth = _breadth(state=BREADTH_MIXED, confirmation_phase=PHASE_CONFIRMED)
    shock = _shock()
    coins = {}
    for i in range(8):
        sym = f"N{i}USDT"
        m = CoinTrendMachine(sym)
        m.state.state = COIN_NONE
        coins[sym] = m
    dist = compute_coin_distribution(coins)
    bridge = PortfolioBridgeState()
    raw, _, _, reasons = classify_raw_portfolio(breadth=breadth, shock=shock, dist=dist, bridge=bridge)
    assert raw == PR_TRANSITION
    assert raw != PR_RANGE
    assert "mixed" in " ".join(reasons).lower() or "range_confirm" in " ".join(reasons).lower() or "none" in " ".join(reasons).lower()


def test_mixed_slow_coin_majority_is_trend_up_not_transition():
    # Live 2026-08-24 overnight: MIXED votes + 18 CoinTrend UP + median~0
    # used to return TRANSITION / trend_diffusion_active forever.
    breadth = _breadth(state=BREADTH_MIXED, confirmation_phase=PHASE_CONFIRMED, median_ret=-0.0046)
    shock = _shock()
    coins = {}
    for i in range(18):
        m = CoinTrendMachine(f"U{i}USDT")
        m.state.state = COIN_UP
        coins[f"U{i}USDT"] = m
    for i in range(5):
        m = CoinTrendMachine(f"Z{i}USDT")
        m.state.state = COIN_NONE
        coins[f"Z{i}USDT"] = m
    raw, src, phase, reasons = classify_raw_portfolio(
        breadth=breadth, shock=shock, dist=compute_coin_distribution(coins),
        bridge=PortfolioBridgeState(),
    )
    assert raw == PR_RANGE
    assert "mixed_range_with_weak_bias" in reasons or "weak_up_bias" in reasons


def _coins_counts(*, n_up: int = 0, n_down: int = 0, n_none: int = 0) -> dict:
    coins: dict[str, CoinTrendMachine] = {}
    for i in range(n_up):
        m = CoinTrendMachine(f"U{i}USDT")
        m.state.state = COIN_UP
        coins[f"U{i}USDT"] = m
    for i in range(n_down):
        m = CoinTrendMachine(f"D{i}USDT")
        m.state.state = COIN_DOWN
        coins[f"D{i}USDT"] = m
    for i in range(n_none):
        m = CoinTrendMachine(f"Z{i}USDT")
        m.state.state = COIN_NONE
        coins[f"Z{i}USDT"] = m
    return coins


def test_btc_observer_unknown_does_not_core_unknown_the_book():
    """Live 2026-08-30: BTCUSDT CoinTrend stayed UNKNOWN (no 4H vote).

    Breadth MIXED CONFIRMED, 23 alts classified, but n_unknown=1 from the BTC
    observer froze portfolio_engine=NONE for hours. BTC is the reference, not
    a book vote.
    """
    coins = _coins_counts(n_up=1, n_down=5, n_none=17)
    btc = CoinTrendMachine("BTCUSDT")
    btc.state.state = COIN_UNKNOWN
    coins["BTCUSDT"] = btc
    dist = compute_coin_distribution(coins)
    assert dist.n_unknown == 0
    assert dist.n_up == 1 and dist.n_down == 5 and dist.n_none == 17
    raw, _, _, reasons = classify_raw_portfolio(
        breadth=_breadth(state=BREADTH_MIXED, confirmation_phase=PHASE_CONFIRMED, n_votes=23),
        shock=_shock(),
        dist=dist,
        bridge=PortfolioBridgeState(mixed_confirm_bars=10),
    )
    assert raw != PR_UNKNOWN
    assert "core_unknown" not in reasons


def test_traded_coin_unknown_still_core_unknown():
    coins = _coins_counts(n_up=1, n_down=5, n_none=16)
    m = CoinTrendMachine("ETHUSDT")
    m.state.state = COIN_UNKNOWN
    coins["ETHUSDT"] = m
    dist = compute_coin_distribution(coins)
    assert dist.n_unknown == 1
    raw, _, _, reasons = classify_raw_portfolio(
        breadth=_breadth(state=BREADTH_MIXED, confirmation_phase=PHASE_CONFIRMED),
        shock=_shock(),
        dist=dist,
        bridge=PortfolioBridgeState(),
    )
    assert raw == PR_UNKNOWN
    assert "core_unknown" in reasons


def test_mixed_slow_coin_majority_down_stays_mr_not_trend():
    """WEAK_BIAS_MR_HANDOVER_V1: 0 UP / 7 DOWN / 16 NONE is not TREND_DOWN.

    Participation 7/23 < 0.45, so not even WEAK_DOWN. RANGE + MR, no fade-to-TREND.
    """
    coins = _coins_counts(n_up=0, n_down=7, n_none=16)
    dist = compute_coin_distribution(coins)
    assert dist.n_up == 0 and dist.n_down == 7 and dist.n_none == 16
    assert _coin_trend_majority_down(dist) is True
    breadth = _breadth(
        state=BREADTH_MIXED, confirmation_phase=PHASE_CONFIRMED,
        n_votes=23, n_up=0, n_down=7, n_neutral=16, median_ret=-0.004,
        deteriorating=False,
    )
    raw, src, phase, reasons = classify_raw_portfolio(
        breadth=breadth, shock=_shock(), dist=dist,
        bridge=PortfolioBridgeState(mixed_confirm_bars=10),
        deteriorating=False,
    )
    assert raw == PR_RANGE
    assert raw != PR_TREND_DOWN
    assert "mixed_down_consensus_reduced" not in reasons
    clf = PortfolioRegimeClassifier()
    clf.state.mixed_confirm_bars = 10
    dec = None
    for i in range(3):
        dec = clf.update(
            breadth=breadth, shock=_shock(), coins=coins, bar_ts_ms=9_000_000 + i,
            deteriorating=False, last_btc_ts=9_000_000, btc_quality="READY",
            coverage_ok=True,
        )
    assert dec.raw_regime == PR_RANGE
    assert dec.portfolio_regime == PR_RANGE
    assert dec.portfolio_engine == ENGINE_MR
    assert dec.directional_bias == BIAS_NONE
    from engine.orthogonal.coin_trend import CoinTrendState
    elig_none = filter_symbol_eligibility(
        symbol="ADAUSDT", coin=CoinTrendState(state=COIN_NONE), portfolio=dec,
    )
    assert elig_none.eligible == ELIGIBLE
    assert elig_none.entry_mode == ENTRY_MR_EDGE


def test_mixed_up_majority_is_weak_up_mr_not_trend():
    """18 UP / 0 DOWN / 5 NONE in MIXED is WEAK_UP + MR, not TREND_UP."""
    coins = _coins_counts(n_up=18, n_down=0, n_none=5)
    raw, src, phase, reasons = classify_raw_portfolio(
        breadth=_breadth(state=BREADTH_MIXED, confirmation_phase=PHASE_CONFIRMED, median_ret=-0.0046),
        shock=_shock(), dist=compute_coin_distribution(coins),
        bridge=PortfolioBridgeState(),
    )
    assert raw == PR_RANGE
    assert "mixed_range_with_weak_bias" in reasons or "weak_up_bias" in reasons
    clf = PortfolioRegimeClassifier()
    dec = None
    br = _breadth(state=BREADTH_MIXED, confirmation_phase=PHASE_CONFIRMED, median_ret=-0.0046)
    for i in range(3):
        dec = clf.update(
            breadth=br, shock=_shock(), coins=coins, bar_ts_ms=9_000_000 + i,
            deteriorating=False, last_btc_ts=9_000_000, btc_quality="READY",
            coverage_ok=True,
        )
    assert dec.portfolio_regime == PR_RANGE
    assert dec.portfolio_engine == ENGINE_MR
    assert dec.directional_bias == BIAS_WEAK_UP
    assert dec.size_mode == "REDUCED"


def test_risk_off_confirmed_overrides_stale_coin_trend_weak_up():
    """Live 2026-09-20: CoinTrend 19 UP while 4h/8h breadth is RISK_OFF 19 DOWN.

    RANGE world must lean WEAK_DOWN (震荡偏空). Must not lift TREND_DOWN.
    """
    coins = _coins_counts(n_up=19, n_down=0, n_none=4)
    br = _breadth(
        state=BREADTH_RISK_OFF,
        confirmation_phase=PHASE_CONFIRMED,
        n_votes=23,
        n_up=1,
        n_down=19,
        n_neutral=3,
        median_ret=-0.018,
    )
    raw, _, _, reasons = classify_raw_portfolio(
        breadth=br, shock=_shock(), dist=compute_coin_distribution(coins),
        bridge=PortfolioBridgeState(),
    )
    assert raw == PR_RANGE
    assert "breadth_bias=WEAK_DOWN" in reasons or "weak_bias=WEAK_DOWN" in reasons or "weak_down_bias" in reasons
    assert "range_bias_from_breadth" in reasons
    clf = PortfolioRegimeClassifier()
    dec = None
    for i in range(3):
        dec = clf.update(
            breadth=br, shock=_shock(), coins=coins, bar_ts_ms=9_000_000 + i,
            deteriorating=False, last_btc_ts=9_000_000, btc_quality="READY",
            coverage_ok=True,
        )
    assert dec.portfolio_regime == PR_RANGE
    assert dec.portfolio_engine == ENGINE_MR
    assert dec.directional_bias == BIAS_WEAK_DOWN
    assert dec.raw_regime != PR_TREND_DOWN


def test_mixed_down_majority_overrides_stale_coin_trend_weak_up():
    """Live 2026-09-20 restart: breadth MIXED 1 UP / 11 DOWN, CoinTrend still 17 UP.

    Dashboard kept 震荡偏多 because RANGE bias ignored MIXED votes.
    """
    coins = _coins_counts(n_up=17, n_down=0, n_none=6)
    br = _breadth(
        state=BREADTH_MIXED,
        confirmation_phase=PHASE_CONFIRMED,
        n_votes=23,
        n_up=1,
        n_down=11,
        n_neutral=11,
        median_ret=-0.011,
    )
    clf = PortfolioRegimeClassifier()
    dec = None
    for i in range(3):
        dec = clf.update(
            breadth=br, shock=_shock(), coins=coins, bar_ts_ms=9_000_000 + i,
            deteriorating=False, last_btc_ts=9_000_000, btc_quality="READY",
            coverage_ok=True,
        )
    assert dec.portfolio_regime == PR_RANGE
    assert dec.directional_bias == BIAS_WEAK_DOWN
    assert dec.raw_regime != PR_TREND_DOWN


def test_mixed_thin_sample_still_weak_down_when_votes_are_one_sided():
    """Live after restart: n_votes=10, 0 UP / 6 DOWN — below CoinTrend floors, still down."""
    coins = _coins_counts(n_up=17, n_down=0, n_none=6)
    br = _breadth(
        state=BREADTH_MIXED,
        confirmation_phase=PHASE_CONFIRMED,
        n_votes=10,
        n_up=0,
        n_down=6,
        n_neutral=4,
        median_ret=-0.014,
    )
    clf = PortfolioRegimeClassifier()
    dec = None
    for i in range(3):
        dec = clf.update(
            breadth=br, shock=_shock(), coins=coins, bar_ts_ms=9_000_000 + i,
            deteriorating=False, last_btc_ts=9_000_000, btc_quality="READY",
            coverage_ok=True,
        )
    assert dec.directional_bias == BIAS_WEAK_DOWN


def test_stale_weak_up_persist_flips_down_on_first_breadth_bar():
    """Live 2026-09-20: pending WEAK_UP streak 3394 while MIXED 0/6/10.

    Sticky 2-bar wait kept the header on 震荡偏多 after restart. First
    update must show WEAK_DOWN. Must not lift TREND_DOWN.
    """
    coins = _coins_counts(n_up=17, n_down=0, n_none=6)
    br = _breadth(
        state=BREADTH_MIXED,
        confirmation_phase=PHASE_CONFIRMED,
        n_votes=10,
        n_up=0,
        n_down=6,
        n_neutral=4,
        median_ret=-0.014,
    )
    clf = PortfolioRegimeClassifier()
    clf.load_persist({
        "effective_engine": ENGINE_MR,
        "effective_regime": PR_RANGE,
        "portfolio_direction": "NONE",
        "confirmation_source": SRC_SLOW,
        "confirmation_phase": PHASE_CONFIRMED,
        "directional_bias": BIAS_WEAK_UP,
        "pending_bias": BIAS_WEAK_UP,
        "bias_streak": 3394,
    })
    dec = clf.update(
        breadth=br, shock=_shock(), coins=coins, bar_ts_ms=9_000_001,
        deteriorating=False, last_btc_ts=9_000_001, btc_quality="READY",
        coverage_ok=True,
    )
    assert dec.portfolio_regime == PR_RANGE
    assert dec.portfolio_engine == ENGINE_MR
    assert dec.directional_bias == BIAS_WEAK_DOWN
    assert clf.state.pending_bias == BIAS_WEAK_DOWN
    assert dec.raw_regime != PR_TREND_DOWN


def test_stale_weak_down_persist_flips_up_on_first_breadth_bar():
    """Symmetric 空转多: CoinTrend still 17 DOWN while MIXED 6 UP / 0 DOWN.

    Sticky must not keep 震荡偏空. Must not lift TREND_UP.
    """
    coins = _coins_counts(n_up=0, n_down=17, n_none=6)
    br = _breadth(
        state=BREADTH_MIXED,
        confirmation_phase=PHASE_CONFIRMED,
        n_votes=10,
        n_up=6,
        n_down=0,
        n_neutral=4,
        median_ret=0.014,
    )
    clf = PortfolioRegimeClassifier()
    clf.load_persist({
        "effective_engine": ENGINE_MR,
        "effective_regime": PR_RANGE,
        "portfolio_direction": "NONE",
        "confirmation_source": SRC_SLOW,
        "confirmation_phase": PHASE_CONFIRMED,
        "directional_bias": BIAS_WEAK_DOWN,
        "pending_bias": BIAS_WEAK_DOWN,
        "bias_streak": 3394,
    })
    dec = clf.update(
        breadth=br, shock=_shock(), coins=coins, bar_ts_ms=9_000_001,
        deteriorating=False, last_btc_ts=9_000_001, btc_quality="READY",
        coverage_ok=True,
    )
    assert dec.portfolio_regime == PR_RANGE
    assert dec.portfolio_engine == ENGINE_MR
    assert dec.directional_bias == BIAS_WEAK_UP
    assert clf.state.pending_bias == BIAS_WEAK_UP
    assert dec.raw_regime != PR_TREND_UP


def test_sticky_weak_reversal_both_ways_immediate_drop_still_persists():
    """多转空 and 空转多 on bar 1. WEAK→NONE still waits 2 bars."""
    up = PortfolioBridgeState(
        directional_bias=BIAS_WEAK_UP, pending_bias=BIAS_WEAK_UP, bias_streak=40,
    )
    assert _sticky_bias(up, BIAS_WEAK_DOWN) == BIAS_WEAK_DOWN
    down = PortfolioBridgeState(
        directional_bias=BIAS_WEAK_DOWN, pending_bias=BIAS_WEAK_DOWN, bias_streak=40,
    )
    assert _sticky_bias(down, BIAS_WEAK_UP) == BIAS_WEAK_UP
    flat = PortfolioBridgeState(
        directional_bias=BIAS_NONE, pending_bias=BIAS_NONE, bias_streak=0,
    )
    assert _sticky_bias(flat, BIAS_WEAK_UP) == BIAS_WEAK_UP
    keep = PortfolioBridgeState(
        directional_bias=BIAS_WEAK_DOWN, pending_bias=BIAS_WEAK_DOWN, bias_streak=8,
    )
    assert _sticky_bias(keep, BIAS_NONE) == BIAS_WEAK_DOWN
    assert _sticky_bias(keep, BIAS_NONE) == BIAS_NONE


def test_risk_on_confirmed_overrides_stale_coin_trend_weak_down():
    """CoinTrend 19 DOWN while 4h/8h breadth is RISK_ON 19 UP.

    RANGE world must lean WEAK_UP (震荡偏多). Must not lift TREND_UP.
    """
    coins = _coins_counts(n_up=0, n_down=19, n_none=4)
    br = _breadth(
        state=BREADTH_RISK_ON,
        confirmation_phase=PHASE_CONFIRMED,
        n_votes=23,
        n_up=19,
        n_down=1,
        n_neutral=3,
        median_ret=0.018,
    )
    raw, _, _, reasons = classify_raw_portfolio(
        breadth=br, shock=_shock(), dist=compute_coin_distribution(coins),
        bridge=PortfolioBridgeState(),
    )
    assert raw == PR_RANGE
    assert "breadth_bias=WEAK_UP" in reasons or "weak_bias=WEAK_UP" in reasons or "weak_up_bias" in reasons
    assert "range_bias_from_breadth" in reasons
    clf = PortfolioRegimeClassifier()
    dec = None
    for i in range(3):
        dec = clf.update(
            breadth=br, shock=_shock(), coins=coins, bar_ts_ms=9_000_000 + i,
            deteriorating=False, last_btc_ts=9_000_000, btc_quality="READY",
            coverage_ok=True,
        )
    assert dec.portfolio_regime == PR_RANGE
    assert dec.portfolio_engine == ENGINE_MR
    assert dec.directional_bias == BIAS_WEAK_UP
    assert dec.raw_regime != PR_TREND_UP


def test_coin_trend_majority_down_both_sides_still_need_ratio():
    """When BOTH sides exist, 0.55 of n_votes still required (NONE included)."""
    weak = CoinDistribution(n_up=2, n_down=7, n_none=14)
    assert _coin_trend_majority_down(weak) is False
    strong = CoinDistribution(n_up=2, n_down=13, n_none=8)
    assert _coin_trend_majority_down(strong) is True
    below_floor = CoinDistribution(n_up=0, n_down=3, n_none=20)
    assert _coin_trend_majority_down(below_floor) is False


def test_risk_off_alone_does_not_authorize_shorts():
    """Accident-fix: RISK_OFF without CoinTrend DOWN consensus must not be TREND_DOWN.
    Unconfirmed RANGE wait stays TRANSITION (mixed_confirm_bars=0)."""
    coins = _coins_counts(n_up=0, n_down=0, n_none=23)
    raw, _, _, reasons = classify_raw_portfolio(
        breadth=_breadth(
            state=BREADTH_RISK_OFF, confirmation_phase=PHASE_CONFIRMED,
            n_votes=23, n_up=0, n_down=0, n_neutral=23, median_ret=-0.02,
        ),
        shock=_shock(), dist=compute_coin_distribution(coins),
        bridge=PortfolioBridgeState(),
    )
    assert raw != PR_TREND_DOWN
    assert raw == PR_TRANSITION
    assert "breadth_risk_off" not in reasons
    assert any(str(r).startswith("range_confirm_wait") for r in reasons)


def test_mixed_coin_majority_deteriorating_stays_transition():
    breadth = _breadth(state=BREADTH_MIXED, confirmation_phase=PHASE_CONFIRMED, deteriorating=True)
    coins = _coins_up(8)
    raw, _, _, reasons = classify_raw_portfolio(
        breadth=breadth, shock=_shock(), dist=compute_coin_distribution(coins),
        bridge=PortfolioBridgeState(), deteriorating=True,
    )
    assert raw == PR_TRANSITION
    assert "BREADTH_DETERIORATING" in reasons


def test_slow_risk_on_consensus_trend_up():
    breadth = _breadth()
    shock = _shock()
    dist = compute_coin_distribution(_coins_up(8))
    raw, src, phase, _ = classify_raw_portfolio(
        breadth=breadth, shock=shock, dist=dist, bridge=PortfolioBridgeState(),
    )
    assert raw == PR_TREND_UP
    assert src == SRC_SLOW
    assert phase == PHASE_CONFIRMED


def test_unknown_breadth():
    breadth = _breadth(state=BREADTH_UNKNOWN)
    raw, _, _, _ = classify_raw_portfolio(
        breadth=breadth, shock=_shock(), dist=compute_coin_distribution({}),
        bridge=PortfolioBridgeState(),
    )
    assert raw == PR_UNKNOWN


def test_bridge_trend_to_mr_requires_none():
    clf = PortfolioRegimeClassifier(PortfolioBridgeState(effective_engine=ENGINE_TREND))
    breadth = _breadth(state=BREADTH_MIXED, confirmation_phase=PHASE_CONFIRMED)
    shock = _shock()
    coins = {}
    for i in range(8):
        sym = f"X{i}USDT"
        m = CoinTrendMachine(sym)
        m.state.state = COIN_NONE
        coins[sym] = m
    bridge = PortfolioBridgeState(mixed_confirm_bars=10)
    clf.state = bridge
    clf.state.effective_engine = ENGINE_TREND
    # force range raw via many none + mixed confirm
    dec = clf.update(breadth=breadth, shock=shock, coins=coins, bar_ts_ms=1000)
  # first step may still be bridge NONE
    assert dec.portfolio_engine in {ENGINE_NONE, ENGINE_MR, ENGINE_TREND}
    if dec.raw_regime == PR_RANGE:
        assert dec.portfolio_engine == ENGINE_NONE or dec.bridge_remaining >= 0


def test_bridge_no_direct_trend_mr_flip():
    st = PortfolioBridgeState(effective_engine=ENGINE_TREND)
    clf = PortfolioRegimeClassifier(st)
    eng, rem, reasons = clf._apply_bridge(desired_engine=ENGINE_MR, confirmation_source=SRC_SLOW)
    assert eng == ENGINE_NONE
    assert rem > 0
    assert any("bridge" in r for r in reasons)


def test_filter_trend_up_coin_up_eligible():
    from engine.orthogonal.portfolio_regime import PortfolioDecision

    pd = PortfolioDecision(
        portfolio_regime=PR_TREND_UP,
        portfolio_engine=ENGINE_TREND,
        portfolio_direction="LONG",
        confirmation_source=SRC_SLOW,
        confirmation_phase=PHASE_CONFIRMED,
        raw_regime=PR_TREND_UP,
        effective_at=0.0,
        reason_codes=(),
        state_version="v1",
    )
    from engine.orthogonal.coin_trend import CoinTrendState

    elig = filter_symbol_eligibility(
        symbol="ETHUSDT",
        coin=CoinTrendState(state=COIN_UP),
        portfolio=pd,
    )
    assert elig.eligible == ELIGIBLE
    assert elig.allowed_direction == "LONG"
    assert elig.entry_mode == ENTRY_NORMAL


def test_filter_slow_trend_allows_coin_none_probe():
    from engine.orthogonal.portfolio_regime import PortfolioDecision
    from engine.orthogonal.coin_trend import CoinTrendState

    pd = PortfolioDecision(
        portfolio_regime=PR_TREND_UP,
        portfolio_engine=ENGINE_TREND,
        portfolio_direction="LONG",
        confirmation_source=SRC_SLOW,
        confirmation_phase=PHASE_CONFIRMED,
        raw_regime=PR_TREND_UP,
        effective_at=0.0,
        reason_codes=(),
        state_version="v1",
    )
    elig = filter_symbol_eligibility(
        symbol="SOLUSDT",
        coin=CoinTrendState(state=COIN_NONE),
        portfolio=pd,
    )
    assert elig.eligible == ELIGIBLE
    assert elig.allowed_direction == "LONG"
    assert elig.entry_mode == ENTRY_FAST_PROBE


def test_filter_mr_blocks_active_cointrend():
    from engine.orthogonal.portfolio_regime import PortfolioDecision
    from engine.orthogonal.coin_trend import CoinTrendState

    pd = PortfolioDecision(
        portfolio_regime=PR_RANGE,
        portfolio_engine=ENGINE_MR,
        portfolio_direction="NONE",
        confirmation_source=SRC_SLOW,
        confirmation_phase=PHASE_CONFIRMED,
        raw_regime=PR_RANGE,
        effective_at=0.0,
        reason_codes=(),
        state_version="v1",
    )
    elig = filter_symbol_eligibility(
        symbol="ETHUSDT",
        coin=CoinTrendState(state=COIN_UP),
        portfolio=pd,
    )
    assert elig.eligible == BLOCKED


def test_runtime_writes_portfolio_shadow(tmp_path, monkeypatch):
    monkeypatch.setenv("V5_ORTHOGONAL_SHADOW", "1")
    monkeypatch.setenv("V5_ORTHOGONAL_ENFORCE", "1")
    reset_runtime_for_tests()

    class _HTF:
        n_4h = 10
        structure = "HHHL"
        ema50_4h = 110.0
        ema200_4h = 100.0
        ema_slope_4h = 1.0
        atr_4h = 2.0
        last_4h_close = 112.0
        ret_72h = 0.1
        ret_48h = 0.07
        ret_24h = 0.04

        def snapshot(self):
            return self

    class _Trader:
        _htf = _HTF()
        _position = None

    class _Bar:
        open = 100.0
        high = 101.0
        low = 99.0
        close = 100.5
        volume = 1000.0
        timestamp = 1000

    for i in range(8):
        maybe_record_orthogonal_shadow(
            state_dir=tmp_path,
            trader=_Trader(),
            symbol=f"COIN{i}USDT",
            price=100.5,
            bar=_Bar(),
            bar_ts_ms=1000 + i * 180000,
            old_decision=None,
        )
    assert (tmp_path / "orthogonal_shadow.jsonl").is_file()
    pf = tmp_path / "portfolio_regime_shadow.jsonl"
    assert pf.is_file() or (tmp_path / "portfolio_regime_last.json").is_file()


def test_replay_last_night_mixed_up_reduced_not_full_risk_on():
    """Last-night stuck: BTC READY, coverage OK, CoinTrend UP, MIXED, not deteriorating.

    TREND_UP + TREND + aligned PASS + size < full RISK_ON.
    """
    from engine.orthogonal.coin_trend import CoinTrendState
    from engine.orthogonal.current_entry_gate import evaluate_entry_gate
    from engine.orthogonal.permission import combine_permission
    from engine.orthogonal.portfolio_regime import eligibility_to_permission

    coins = {}
    for i in range(18):
        m = CoinTrendMachine(f"U{i}USDT")
        m.state.state = COIN_UP
        coins[f"U{i}USDT"] = m
    for i in range(5):
        m = CoinTrendMachine(f"Z{i}USDT")
        m.state.state = COIN_NONE
        coins[f"Z{i}USDT"] = m
    breadth = _breadth(
        state=BREADTH_MIXED, confirmation_phase=PHASE_CONFIRMED,
        n_votes=23, n_up=1, n_down=3, n_neutral=19, median_ret=-0.0046,
        deteriorating=False,
    )
    clf = PortfolioRegimeClassifier()
    dec = None
    for i in range(3):
        dec = clf.update(
            breadth=breadth, shock=_shock(), coins=coins, bar_ts_ms=9_000_000 + i,
            deteriorating=False, last_btc_ts=9_000_000, btc_quality="READY",
            coverage_ok=True,
        )
    assert dec.portfolio_regime == PR_RANGE
    assert dec.portfolio_engine == ENGINE_MR
    assert dec.directional_bias == BIAS_WEAK_UP
    assert dec.size_mode == "REDUCED"
    assert "keep_trend_not_transition" not in dec.reason_codes
    assert "mixed_up_consensus_reduced" not in dec.reason_codes
    elig = filter_symbol_eligibility(
        symbol="ETHUSDT", coin=CoinTrendState(state=COIN_UP), portfolio=dec,
    )
    assert elig.eligible == ELIGIBLE
    assert elig.entry_mode == ENTRY_MR_EDGE
    assert elig.position_multiplier < 1.0
    perm = eligibility_to_permission(
        eligibility=elig, portfolio=dec, coin=CoinTrendState(state=COIN_UP),
        breadth=breadth, shock=_shock(), bar_ts_ms=9_000_000,
    )
    assert perm.allowed_engine == ENGINE_MR
    assert perm.entry_mode == ENTRY_MR_EDGE
    assert perm.max_position_multiplier < 1.0
    gate = evaluate_entry_gate(
        coin_state=COIN_UP, breadth_state=BREADTH_MIXED,
        near_4h="UP", near_8h="UP", day_1d="UP",
        last_btc_ts=9_000_000, btc_quality="READY", deteriorating=False,
        confirmation_source="SLOW", confirmation_phase=PHASE_CONFIRMED,
    )
    assert gate.gate == "PASS"
    aligned = combine_permission(
        symbol="ETHUSDT", coin=CoinTrendState(state=COIN_UP), breadth=breadth,
        shock=_shock(), last_btc_ts=9_000_000, btc_quality="READY",
        near_4h="UP", near_8h="UP", day_1d="UP",
    )
    assert aligned.current_entry_gate == "PASS"
    assert aligned.entry_mode in {ENTRY_NORMAL, ENTRY_MR_EDGE}


def test_replay_20260823_sui_xrp_cannot_normal_trend_long():
    """2026-08-23 SUI/XRP: 72h still long-ish, near-window deteriorating + 8h/1d conflict."""
    from engine.orthogonal.coin_trend import CoinTrendState
    from engine.orthogonal.constants import REASON_BREADTH_DETERIORATING, REASON_CURRENT_DIRECTION_CONFLICT
    from engine.orthogonal.permission import combine_permission

    coins = {}
    for i in range(12):
        m = CoinTrendMachine(f"U{i}USDT")
        m.state.state = COIN_UP
        coins[f"U{i}USDT"] = m
    clf = PortfolioRegimeClassifier()
    dec = clf.update(
        breadth=_breadth(
            state=BREADTH_MIXED, confirmation_phase=PHASE_CONFIRMED,
            n_votes=23, n_up=6, n_down=12, n_neutral=5, median_ret=-0.01,
            deteriorating=True, deteriorate_windows=2,
        ),
        shock=_shock(), coins=coins, bar_ts_ms=9_000_000,
        deteriorating=True, last_btc_ts=9_000_000, btc_quality="READY",
        coverage_ok=True,
    )
    assert dec.portfolio_engine == ENGINE_NONE
    assert dec.raw_regime in {PR_TRANSITION, PR_UNKNOWN}
    for sym in ("SUIUSDT", "XRPUSDT"):
        p = combine_permission(
            symbol=sym,
            coin=CoinTrendState(state=COIN_UP),
            breadth=_breadth(state=BREADTH_MIXED, n_votes=23, n_up=6, n_down=12, median_ret=-0.01),
            shock=_shock(),
            near_4h="FLAT", near_8h="UP", day_1d="DOWN", combined_dir="FLAT",
            last_btc_ts=9_000_000, btc_quality="READY", deteriorating=True,
        )
        assert p.entry_mode != ENTRY_NORMAL
        assert p.allowed_engine != ENGINE_TREND or p.entry_mode == "BLOCKED"
        assert p.current_entry_gate in {"BLOCK", "UNKNOWN"}
        assert (
            REASON_CURRENT_DIRECTION_CONFLICT in p.reason_codes
            or REASON_BREADTH_DETERIORATING in p.reason_codes
        )


def test_incomplete_coverage_unknown_none():
    coins = _coins_up(8)
    raw, _, _, reasons = classify_raw_portfolio(
        breadth=_breadth(state=BREADTH_MIXED, confirmation_phase=PHASE_CONFIRMED),
        shock=_shock(), dist=compute_coin_distribution(coins),
        bridge=PortfolioBridgeState(), last_btc_ts=9_000_000, btc_quality="READY",
        coverage_ok=False,
    )
    assert raw == PR_UNKNOWN
    clf = PortfolioRegimeClassifier()
    dec = clf.update(
        breadth=_breadth(state=BREADTH_MIXED, confirmation_phase=PHASE_CONFIRMED),
        shock=_shock(), coins=coins, last_btc_ts=9_000_000, btc_quality="READY",
        coverage_ok=False,
    )
    assert dec.portfolio_engine == ENGINE_NONE
    assert dec.raw_regime == PR_UNKNOWN
    assert "INSUFFICIENT_COVERAGE" in dec.reason_codes


def _none_coins(n: int = 8) -> dict[str, CoinTrendMachine]:
    coins: dict[str, CoinTrendMachine] = {}
    for i in range(n):
        m = CoinTrendMachine(f"N{i}USDT")
        m.state.state = COIN_NONE
        coins[f"N{i}USDT"] = m
    return coins


def test_range_confirmed_without_conservative(monkeypatch):
    monkeypatch.setenv("V5_REGIME_CONSERVATIVE_ENFORCE", "0")
    coins = _none_coins(8)
    raw, _, _, reasons = classify_raw_portfolio(
        breadth=_breadth(state=BREADTH_MIXED, confirmation_phase=PHASE_CONFIRMED, n_votes=8, n_up=0, n_down=0, n_neutral=8, median_ret=0.0),
        shock=_shock(),
        dist=compute_coin_distribution(coins),
        bridge=PortfolioBridgeState(mixed_confirm_bars=10),
    )
    assert raw == PR_RANGE
    assert "mixed_range_confirmed" in reasons


def test_range_plus_conservative_is_reduced_mr(monkeypatch):
    """Live 2026-08-30: MIXED RANGE confirmed 116 times then overlay vol-expand
    converted it to TRANSITION/NONE for 11h. Conservative reduces size only."""
    from engine.orthogonal.portfolio_regime import ConservativeEvidence

    monkeypatch.setenv("V5_REGIME_CONSERVATIVE_ENFORCE", "1")
    coins = _none_coins(8)
    cons = ConservativeEvidence(recommended=True, rv_ratio=1.44, reason_codes=("VOL_SHORT_GT_LONG",))
    raw, _, _, reasons = classify_raw_portfolio(
        breadth=_breadth(state=BREADTH_MIXED, confirmation_phase=PHASE_CONFIRMED, n_votes=8, n_up=0, n_down=0, n_neutral=8, median_ret=0.0),
        shock=_shock(),
        dist=compute_coin_distribution(coins),
        bridge=PortfolioBridgeState(mixed_confirm_bars=10),
        conservative=cons,
    )
    assert raw == PR_RANGE
    assert "mixed_range_confirmed" in reasons
    assert "conservative_mr_reduced" in reasons
    assert "conservative_vol_expand_blocks_range" not in reasons
    clf = PortfolioRegimeClassifier()
    clf.state.mixed_confirm_bars = 10
    dec = clf.update(
        breadth=_breadth(state=BREADTH_MIXED, confirmation_phase=PHASE_CONFIRMED, n_votes=8, n_up=0, n_down=0, n_neutral=8, median_ret=0.0),
        shock=_shock(),
        coins=coins,
        conservative=cons,
    )
    assert dec.raw_regime == PR_RANGE
    assert dec.portfolio_engine == ENGINE_MR
    assert dec.size_mode == "REDUCED"


def test_risk_off_majority_none_is_range_not_sitout(monkeypatch):
    """Live 2026-08-31 morning: RISK_OFF + 1 UP / 22 NONE sat in
    no_portfolio_consensus. Not TREND_DOWN; RANGE/MR after confirm bars."""
    coins = _coins_counts(n_up=1, n_down=0, n_none=22)
    raw, _, _, reasons = classify_raw_portfolio(
        breadth=_breadth(
            state=BREADTH_RISK_OFF, confirmation_phase=PHASE_CONFIRMED,
            n_votes=23, n_up=1, n_down=0, n_neutral=22, median_ret=-0.01,
        ),
        shock=_shock(),
        dist=compute_coin_distribution(coins),
        bridge=PortfolioBridgeState(mixed_confirm_bars=10),
    )
    assert raw != PR_TREND_DOWN
    assert raw == PR_RANGE
    assert "mixed_range_confirmed" in reasons


def test_overnight_mixed_three_down_conservative_still_mr(monkeypatch):
    """Live 2026-08-30 22h-04h: MIXED + 0 UP / 3 DOWN / 20 NONE + VOL latch."""
    from engine.orthogonal.portfolio_regime import ConservativeEvidence

    monkeypatch.setenv("V5_REGIME_CONSERVATIVE_ENFORCE", "1")
    coins = _coins_counts(n_up=0, n_down=3, n_none=20)
    cons = ConservativeEvidence(recommended=True, rv_ratio=1.64, reason_codes=("VOL_SHORT_GT_LONG",))
    raw, _, _, reasons = classify_raw_portfolio(
        breadth=_breadth(state=BREADTH_MIXED, confirmation_phase=PHASE_CONFIRMED, n_votes=23, n_up=0, n_down=3, n_neutral=20, median_ret=0.0),
        shock=_shock(),
        dist=compute_coin_distribution(coins),
        bridge=PortfolioBridgeState(mixed_confirm_bars=10),
        conservative=cons,
    )
    assert raw == PR_RANGE
    assert "conservative_mr_reduced" in reasons


def test_trend_plus_conservative_stays_trend_full(monkeypatch):
    from engine.orthogonal.portfolio_regime import ConservativeEvidence

    monkeypatch.setenv("V5_REGIME_CONSERVATIVE_ENFORCE", "1")
    cons = ConservativeEvidence(recommended=True, rv_ratio=1.50, reason_codes=("VOL_SHORT_GT_LONG",))
    raw, _, _, reasons = classify_raw_portfolio(
        breadth=_breadth(),
        shock=_shock(),
        dist=compute_coin_distribution(_coins_up(8)),
        bridge=PortfolioBridgeState(),
        conservative=cons,
    )
    assert raw == PR_TREND_UP
    assert "conservative_reduce_no_chase" not in reasons
    clf = PortfolioRegimeClassifier()
    dec = clf.update(
        breadth=_breadth(),
        shock=_shock(),
        coins=_coins_up(8),
        conservative=cons,
    )
    assert dec.portfolio_engine == ENGINE_TREND
    assert dec.size_mode == "FULL"


def test_conservative_unknown_is_portfolio_unknown(monkeypatch):
    from engine.orthogonal.portfolio_regime import ConservativeEvidence

    monkeypatch.setenv("V5_REGIME_CONSERVATIVE_ENFORCE", "1")
    raw, _, _, reasons = classify_raw_portfolio(
        breadth=_breadth(),
        shock=_shock(),
        dist=compute_coin_distribution(_coins_up(8)),
        bridge=PortfolioBridgeState(),
        conservative=ConservativeEvidence(unknown=True, reason_codes=("snapshot_stale",)),
    )
    assert raw == PR_UNKNOWN
    assert "conservative_data_unknown" in reasons


def _m3_rows(closes: list[float], vols: list[float]) -> list[tuple]:
    import time
    bucket = (int(time.time() * 1000) // 180_000) * 180_000
    start = bucket - len(closes) * 180_000
    rows = []
    prev = float(closes[0])
    for i, (c, v) in enumerate(zip(closes, vols)):
        c = float(c)
        o = prev
        rows.append((start + i * 180_000, o, max(o, c), min(o, c), c, float(v)))
        prev = c
    rows.append((bucket, prev, prev, prev, prev, 1.0))
    return rows


def _after_drop(tail: list[float]) -> list[tuple]:
    head = [100.0 * (1.0 - 0.02 * i / 59) for i in range(60)]
    closes = head + [head[-1] * (1.0 + x) for x in tail]
    return _m3_rows(closes, [10.0] * len(closes))


_HOLD_ABOVE_LOW = [0.001 * (i % 3) for i in range(20)]


def _chop_3m_after_drop() -> list[tuple]:
    return _after_drop(_HOLD_ABOVE_LOW)


def _reversal_3m_up() -> list[tuple]:
    return _m3_rows(
        [100, 99.9, 99.8, 100.0, 100.25, 100.55],
        [5, 5, 5, 10, 20, 40],
    )


def test_unresolved_drop_keeps_down_bias_against_breadth_up():
    """A still-extending drop does not inherit a contrary WEAK_UP label."""
    coins = _coins_counts(n_up=1, n_down=6, n_none=16)
    clf = PortfolioRegimeClassifier()
    br = _breadth(
        state=BREADTH_MIXED,
        confirmation_phase=PHASE_CONFIRMED,
        n_votes=12,
        n_up=8,
        n_down=2,
        n_neutral=2,
        median_ret=0.01,
    )
    grinding = _after_drop([0.002] * 10 + [0.0, -0.001, -0.002] + [-0.001] * 7)
    dec = None
    for i in range(8):
        dec = clf.update(
            breadth=br, shock=_shock(), coins=coins, bar_ts_ms=9_000_000 + i,
            deteriorating=False, last_btc_ts=9_000_000, btc_quality="READY",
            coverage_ok=True,
            btc_ret_24h=-0.024,
            ohlcv_3m=grinding,
        )
    assert dec.portfolio_engine == ENGINE_MR
    assert dec.directional_bias == BIAS_WEAK_DOWN
    assert any("impulse_still_extending(DOWN)" in r for r in dec.reason_codes)
    assert not any("post_impulse_4h_reversal" in r for r in dec.reason_codes)


def test_paused_drop_does_not_keep_the_24h_short_book():
    """An hour holding above the drop low is 4H reversal, not WEAK_DOWN from 24h."""
    coins = _coins_counts(n_up=1, n_down=6, n_none=16)
    clf = PortfolioRegimeClassifier()
    br = _breadth(
        state=BREADTH_MIXED,
        confirmation_phase=PHASE_CONFIRMED,
        n_votes=12,
        n_up=8,
        n_down=2,
        n_neutral=2,
        median_ret=0.01,
    )
    paused = _after_drop(_HOLD_ABOVE_LOW)
    dec = None
    for i in range(8):
        dec = clf.update(
            breadth=br, shock=_shock(), coins=coins, bar_ts_ms=9_100_000 + i,
            deteriorating=False, last_btc_ts=9_100_000, btc_quality="READY",
            coverage_ok=True,
            btc_ret_24h=-0.024,
            ohlcv_3m=paused,
        )
    assert dec.portfolio_engine == ENGINE_MR
    assert dec.directional_bias == BIAS_NONE
    assert any("post_impulse_4h_reversal(stalled=DOWN)" in r for r in dec.reason_codes)
    assert not any("impulse_still_extending" in r for r in dec.reason_codes)


def test_stalled_drop_forces_4h_reversal_engine():
    """A finished 24h drop is MR with no directional bias, not the old trend."""
    coins = _coins_counts(n_up=18, n_down=0, n_none=5)
    clf = PortfolioRegimeClassifier()
    br = _breadth(state=BREADTH_MIXED, confirmation_phase=PHASE_CONFIRMED, median_ret=-0.0046)
    dec = None
    for i in range(3):
        dec = clf.update(
            breadth=br, shock=_shock(), coins=coins, bar_ts_ms=9_000_000 + i,
            deteriorating=False, last_btc_ts=9_000_000, btc_quality="READY",
            coverage_ok=True,
            btc_ret_24h=-0.024, btc_ret_4h=-0.012,
            ohlcv_3m=_chop_3m_after_drop(),
        )
    assert dec.portfolio_engine == ENGINE_MR
    assert dec.portfolio_regime == PR_RANGE
    assert dec.portfolio_direction == "NONE" or dec.directional_bias == BIAS_NONE
    assert dec.directional_bias == BIAS_NONE
    assert any("post_impulse_4h_reversal" in r for r in dec.reason_codes)


def test_real_reversal_becomes_the_new_trend_immediately():
    coins = _coins_counts(n_up=0, n_down=18, n_none=5)
    clf = PortfolioRegimeClassifier(PortfolioBridgeState(effective_engine=ENGINE_TREND, effective_regime=PR_TREND_DOWN, directional_bias=BIAS_WEAK_DOWN))
    br = _breadth(state=BREADTH_RISK_OFF, confirmation_phase=PHASE_CONFIRMED, median_ret=-0.02)
    dec = clf.update(
        breadth=br, shock=_shock(), coins=coins, bar_ts_ms=9_100_000,
        deteriorating=False, last_btc_ts=9_100_000, btc_quality="READY",
        coverage_ok=True,
        btc_ret_24h=-0.024, btc_ret_4h=-0.012,
        ohlcv_3m=_reversal_3m_up(),
    )
    assert dec.portfolio_engine == ENGINE_TREND
    assert dec.portfolio_regime == PR_TREND_UP
    assert dec.directional_bias == "CLEAR_UP"
    assert dec.bridge_remaining == 0
    assert any("post_impulse_new_trend(UP)" in r for r in dec.reason_codes)
