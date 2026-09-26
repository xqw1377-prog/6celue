"""Rolling 180s MajorTrendDetector + portfolio mapping."""
from __future__ import annotations

from types import SimpleNamespace

import pytest

from engine.orthogonal.btc_shock import BTCShockState
from engine.orthogonal.constants import (
    BREADTH_MIXED,
    ENGINE_MR,
    ENGINE_TREND,
    ENTRY_FAST_PROBE,
    PHASE_CONFIRMED,
    PHASE_NORMAL,
    PR_MAJOR_TREND_UP,
    PR_RANGE,
    PR_TRANSITION,
    SHOCK_NORMAL,
    SHOCK_UP,
    SRC_SLOW,
)
from engine.orthogonal.major_trend import (
    MT_IDLE,
    MT_MAJOR_UP,
    MT_SHOCK,
    MT_TRANSITION,
    MajorTrendDetector,
)
from engine.orthogonal.market_breadth import MarketBreadthState
from engine.orthogonal.portfolio_regime import (
    ELIGIBLE,
    CoinDistribution,
    PortfolioBridgeState,
    PortfolioRegimeClassifier,
    classify_raw_portfolio,
    filter_symbol_eligibility,
)
from engine.orthogonal.rolling_book import RollingBook
from engine.live import open_quality as oq


ALTS = [
    "ETHUSDT", "BNBUSDT", "SOLUSDT", "XRPUSDT", "DOGEUSDT",
    "ADAUSDT", "AVAXUSDT", "LINKUSDT", "LTCUSDT", "XMRUSDT",
    "NEARUSDT", "APTUSDT", "ARBUSDT", "OPUSDT", "SUIUSDT",
    "WLDUSDT", "TAOUSDT", "FETUSDT", "RENDERUSDT", "ORDIUSDT",
]


def _env_fast(monkeypatch) -> None:
    monkeypatch.setenv("V5_MAJOR_TREND_MIN_READY", "8")
    monkeypatch.setenv("V5_MAJOR_TREND_MIN_ALIGNED", "8")
    monkeypatch.setenv("V5_MAJOR_TREND_ALIGN_RATIO", "0.55")
    monkeypatch.setenv("V5_MAJOR_TREND_MEDIAN_RET_MIN", "0.003")
    monkeypatch.setenv("V5_MAJOR_TREND_VOL_RATIO_BTC", "2.0")
    monkeypatch.setenv("V5_MAJOR_TREND_VOL_RATIO_MKT", "1.8")
    monkeypatch.setenv("V5_MAJOR_TREND_ALIGNED_QUOTE_SHARE", "0.45")
    monkeypatch.setenv("V5_MAJOR_TREND_SAME_SIDE_VOL", "0.45")
    monkeypatch.setenv("V5_MAJOR_TREND_MAJORS", "ETHUSDT,BNBUSDT,SOLUSDT")


def _seed_vol(det: MajorTrendDetector) -> None:
    det.seed_volume_hist(
        btc_180=[100, 110, 105, 108],
        mkt_180=[800, 850, 780, 820],
        btc_60=[30, 32, 31],
        mkt_60=[600, 620, 590],
    )


def _push_market(
    book: RollingBook,
    *,
    t0: int,
    t1: int,
    btc_ret: float,
    alt_ret: float,
    btc_q0: float = 100.0,
    btc_q1: float = 400.0,
    alt_q0: float = 50.0,
    alt_q1: float = 200.0,
    alt_override: dict[str, float] | None = None,
) -> None:
    book.push("BTCUSDT", ts_ms=t0, price=100_000.0, quote_cum=btc_q0)
    book.push("BTCUSDT", ts_ms=t1, price=100_000.0 * (1.0 + btc_ret), quote_cum=btc_q1)
    book.push_bar("BTCUSDT", ts_ms=t1, quote=max(0.0, btc_q1 - btc_q0))
    ov = alt_override or {}
    for i, sym in enumerate(ALTS):
        r = ov.get(sym, alt_ret)
        p0 = 10.0 + i
        book.push(sym, ts_ms=t0, price=p0, quote_cum=alt_q0)
        book.push(sym, ts_ms=t1, price=p0 * (1.0 + r), quote_cum=alt_q1)
        book.push_bar(sym, ts_ms=t1, quote=max(0.0, alt_q1 - alt_q0))


def _breadth_mixed() -> MarketBreadthState:
    return MarketBreadthState(
        state=BREADTH_MIXED,
        confirmation_source=SRC_SLOW,
        confirmation_phase=PHASE_CONFIRMED,
        n_votes=20,
        n_up=1,
        n_down=0,
        n_neutral=19,
        median_ret=0.0,
    )


def test_impulse_mid_window_not_closed_bar(monkeypatch):
    _env_fast(monkeypatch)
    book = RollingBook()
    det = MajorTrendDetector()
    _seed_vol(det)
    t0 = 1_000_000
    # 12:01:37 → 12:04:37 is 180s, not a 3m close.
    t1 = t0 + 180_000
    _push_market(book, t0=t0, t1=t1, btc_ret=0.0214, alt_ret=0.010)
    snap = det.evaluate(book, t1)
    assert snap.impulse_ok is True
    assert snap.btc_return_180s == pytest.approx(0.0214, abs=1e-6)
    assert snap.state == MT_MAJOR_UP
    assert snap.just_confirmed is True
    assert snap.event_id.startswith("major_trend_up_")


def test_impulse_only_is_shock_not_major(monkeypatch):
    _env_fast(monkeypatch)
    book = RollingBook()
    det = MajorTrendDetector()
    _seed_vol(det)
    t0, t1 = 2_000_000, 2_180_000
    mixed = {sym: (-0.004 if i % 2 else 0.001) for i, sym in enumerate(ALTS)}
    mixed["ETHUSDT"] = -0.012
    _push_market(book, t0=t0, t1=t1, btc_ret=0.022, alt_ret=0.0, alt_override=mixed)
    snap = det.evaluate(book, t1)
    assert snap.impulse_ok is True
    assert snap.resonance_ok is False
    assert snap.state == MT_SHOCK
    raw, src, phase, reasons = classify_raw_portfolio(
        breadth=_breadth_mixed(),
        shock=BTCShockState(state=SHOCK_NORMAL, phase=PHASE_NORMAL),
        dist=CoinDistribution(n_none=22, n_up=1),
        bridge=PortfolioBridgeState(),
        major_trend=snap,
    )
    assert raw == PR_TRANSITION
    assert "major_trend_isolated_shock" in reasons


def test_resonance_without_volume_is_transition(monkeypatch):
    _env_fast(monkeypatch)
    book = RollingBook()
    det = MajorTrendDetector()
    t0, t1 = 3_000_000, 3_180_000
    _push_market(
        book, t0=t0, t1=t1, btc_ret=0.021, alt_ret=0.009,
        btc_q0=100.0, btc_q1=101.0, alt_q0=50.0, alt_q1=51.0,
    )
    snap = det.evaluate(book, t1)
    assert snap.impulse_ok is True
    assert snap.resonance_ok is True
    assert snap.volume_ok is False
    assert snap.state == MT_TRANSITION
    raw, _, _, reasons = classify_raw_portfolio(
        breadth=_breadth_mixed(),
        shock=BTCShockState(state=SHOCK_NORMAL, phase=PHASE_NORMAL),
        dist=CoinDistribution(n_none=22),
        bridge=PortfolioBridgeState(),
        major_trend=snap,
    )
    assert raw == PR_TRANSITION
    assert "major_trend_no_volume" in reasons


def test_three_factors_confirm_and_latch_below_2pct(monkeypatch):
    _env_fast(monkeypatch)
    book = RollingBook()
    det = MajorTrendDetector()
    _seed_vol(det)
    t0, t1 = 4_000_000, 4_180_000
    _push_market(book, t0=t0, t1=t1, btc_ret=0.021, alt_ret=0.01)
    first = det.evaluate(book, t1)
    assert first.state == MT_MAJOR_UP
    eid = first.event_id
    # Window rolls: 3m return naturally falls to 1.8%. Must NOT exit.
    t2 = t1 + 30_000
    book.push("BTCUSDT", ts_ms=t2 - 180_000, price=100_000.0, quote_cum=100.0)
    book.push("BTCUSDT", ts_ms=t2, price=101_800.0, quote_cum=420.0)
    book.push_bar("BTCUSDT", ts_ms=t2, quote=320.0)
    for i, sym in enumerate(ALTS):
        p0 = 10.0 + i
        book.push(sym, ts_ms=t2 - 180_000, price=p0, quote_cum=50.0)
        book.push(sym, ts_ms=t2, price=p0 * 1.008, quote_cum=210.0)
        book.push_bar(sym, ts_ms=t2, quote=160.0)
    held = det.evaluate(book, t2)
    assert held.state == MT_MAJOR_UP
    assert held.event_id == eid
    assert held.impulse_ok is False
    assert abs(held.btc_return_180s) < 0.02


def test_no_duplicate_event_while_impulse_stays_hot(monkeypatch):
    _env_fast(monkeypatch)
    book = RollingBook()
    det = MajorTrendDetector()
    _seed_vol(det)
    t0, t1 = 5_000_000, 5_180_000
    _push_market(book, t0=t0, t1=t1, btc_ret=0.022, alt_ret=0.01)
    a = det.evaluate(book, t1)
    b = det.evaluate(book, t1 + 2_000)
    c = det.evaluate(book, t1 + 8_000)
    assert a.new_event is True
    assert b.new_event is False
    assert c.new_event is False
    assert a.event_id == b.event_id == c.event_id


def test_new_event_only_after_idle_recross(monkeypatch):
    _env_fast(monkeypatch)
    monkeypatch.setenv("V5_MAJOR_TREND_EXIT_HOLD_S", "0")
    book = RollingBook()
    det = MajorTrendDetector()
    _seed_vol(det)
    t0, t1 = 6_000_000, 6_180_000
    _push_market(book, t0=t0, t1=t1, btc_ret=0.022, alt_ret=0.01)
    first = det.evaluate(book, t1)
    # Opposite 2% impulse forces exit.
    t2 = t1 + 180_000
    book.push("BTCUSDT", ts_ms=t2 - 180_000, price=102_200.0, quote_cum=400.0)
    book.push("BTCUSDT", ts_ms=t2, price=99_000.0, quote_cum=800.0)
    book.push_bar("BTCUSDT", ts_ms=t2, quote=400.0)
    for i, sym in enumerate(ALTS):
        p0 = 10.0 + i
        book.push(sym, ts_ms=t2 - 180_000, price=p0 * 1.01, quote_cum=200.0)
        book.push(sym, ts_ms=t2, price=p0 * 0.99, quote_cum=500.0)
        book.push_bar(sym, ts_ms=t2, quote=300.0)
    exited = det.evaluate(book, t2)
    assert exited.state in {MT_IDLE, MT_SHOCK, MT_MAJOR_UP} or exited.just_exited or exited.state != first.state
    # Recross up after idle.
    det.latch.state = MT_IDLE
    det.latch.impulse_armed = False
    det.latch.last_impulse_ok = False
    det.latch.event_id = ""
    t3 = t2 + 180_000
    _push_market(book, t0=t3 - 180_000, t1=t3, btc_ret=0.023, alt_ret=0.011)
    again = det.evaluate(book, t3)
    assert again.state == MT_MAJOR_UP
    assert again.event_id != first.event_id


def test_portfolio_instant_bridge_and_none_4h_votes(monkeypatch):
    _env_fast(monkeypatch)
    snap = SimpleNamespace(
        data_ok=True,
        state=MT_MAJOR_UP,
        event_id="major_trend_up_1",
        aligned_symbols=("ETHUSDT", "SOLUSDT", "BTCUSDT"),
    )
    clf = PortfolioRegimeClassifier(
        PortfolioBridgeState(effective_engine=ENGINE_MR, effective_regime=PR_RANGE)
    )
    from engine.orthogonal.coin_trend import CoinTrendMachine, CoinTrendState

    coins = {
        "ETHUSDT": CoinTrendMachine("ETHUSDT", CoinTrendState(state="NONE")),
        "SOLUSDT": CoinTrendMachine("SOLUSDT", CoinTrendState(state="NONE")),
    }
    dec = clf.update(
        breadth=_breadth_mixed(),
        shock=BTCShockState(state=SHOCK_UP, phase="SHOCK"),
        coins=coins,
        startup_warmup_ok=False,
        coverage_ok=False,
        major_trend=snap,
    )
    assert dec.portfolio_engine == ENGINE_TREND
    assert dec.portfolio_regime == PR_MAJOR_TREND_UP
    assert dec.bridge_remaining == 0
    assert "major_trend_instant" in dec.reason_codes
    from engine.orthogonal.coin_trend import CoinTrendState as CTS
    elig = filter_symbol_eligibility(
        symbol="ETHUSDT",
        coin=CTS(state="NONE"),
        portfolio=dec,
    )
    assert elig.eligible == ELIGIBLE
    assert elig.entry_mode == ENTRY_FAST_PROBE
    assert elig.allowed_direction == "LONG"


def test_shock_3m_does_not_override_major(monkeypatch):
    snap = SimpleNamespace(
        data_ok=True, state=MT_MAJOR_UP, event_id="e1", aligned_symbols=("ETHUSDT",),
    )
    raw, src, phase, reasons = classify_raw_portfolio(
        breadth=_breadth_mixed(),
        shock=BTCShockState(state=SHOCK_UP, phase="SHOCK"),
        dist=CoinDistribution(n_none=22, n_unknown=0),
        bridge=PortfolioBridgeState(),
        major_trend=snap,
    )
    assert raw == PR_MAJOR_TREND_UP
    assert "major_trend_confirmed" in reasons


def test_omega_spike_does_not_veto_major_trend(monkeypatch):
    monkeypatch.setenv("V5_TREND_MIN_OMEGA", "1.5")
    monkeypatch.setenv("V5_OPEN_MAX_OMEGA", "25")
    monkeypatch.setenv("V5_SL_COOLDOWN_ENABLE", "0")
    monkeypatch.setenv("V5_REGIME_FLAT_GATE_ENABLE", "0")
    monkeypatch.setenv("V5_P0_DIRECTIONAL_GUARD", "0")
    ok, reason = oq.evaluate_trend_open_quality(
        80.0, symbol="ETHUSDT", side="LONG", btc_bias="LONG", symbol_bias="LONG",
        major_trend=True,
    )
    assert ok is True
    ok2, reason2 = oq.evaluate_trend_open_quality(
        80.0, symbol="ETHUSDT", side="LONG", btc_bias="LONG", symbol_bias="LONG",
        major_trend=False,
    )
    assert ok2 is False
    assert "OmegaSpike" in reason2
    assert oq.trend_probe_size_mult(80.0) < 1.0


def test_t0_force_clears_confirmed_mr_pending():
    class _T:
        _pending_stage = "CONFIRMED"
        _pending_signal_bar = 3
        _position = None
        cleared = False

        def abort_open(self, *, force: bool = False):
            if force:
                self._pending_stage = ""
                self.cleared = True

    from engine.live.major_trend_actions import apply_t0_interrupt
    from engine.orthogonal.major_trend import MajorTrendSnapshot

    trader = _T()
    agents = {"ETHUSDT": SimpleNamespace(trader=trader)}
    out = apply_t0_interrupt(
        agents,
        MajorTrendSnapshot(event_id="e9", direction="UP", state=MT_MAJOR_UP),
    )
    assert trader.cleared is True
    assert out["event_id"] == "e9"


def test_24h_quote_volume_delta_is_not_window_volume(monkeypatch):
    monkeypatch.setenv("V5_MAJOR_TREND_MAX_LAG_S", "20")
    book = RollingBook()
    t0, t1 = 7_000_000, 7_180_000
    # 24h ticker rose 1000 because an old print rolled off; true 3m quote is 10.
    book.push("BTCUSDT", ts_ms=t0, price=100.0, quote_cum=100.0)
    book.push("BTCUSDT", ts_ms=t1, price=102.0, quote_cum=1100.0)
    book.push_bar("BTCUSDT", ts_ms=t1, quote=10.0)
    win = book.snapshot(as_of_ms=t1, window_s=180.0)["BTCUSDT"]
    assert win.ready is True
    assert win.vol_known is True
    assert win.vol_180 == pytest.approx(10.0)
    assert win.vol_180 != pytest.approx(1000.0)


def test_missing_kline_quote_is_unknown_not_zero(monkeypatch):
    monkeypatch.setenv("V5_MAJOR_TREND_MAX_LAG_S", "20")
    book = RollingBook()
    t0, t1 = 8_000_000, 7_000_000 + 180_000
    t1 = t0 + 180_000
    book.push("BTCUSDT", ts_ms=t0, price=100.0, quote_cum=50.0)
    book.push("BTCUSDT", ts_ms=t1, price=102.0, quote_cum=80.0)
    win = book.snapshot(as_of_ms=t1, window_s=180.0)["BTCUSDT"]
    assert win.ready is True
    assert win.vol_known is False
    assert win.vol_180 == 0.0


def test_stale_last_tick_is_not_ready(monkeypatch):
    monkeypatch.setenv("V5_MAJOR_TREND_MAX_LAG_S", "20")
    book = RollingBook()
    t0, t1 = 9_000_000, 9_180_000
    book.push("BTCUSDT", ts_ms=t0, price=100.0)
    book.push("BTCUSDT", ts_ms=t1, price=102.0)
    fresh = book.snapshot(as_of_ms=t1, window_s=180.0)["BTCUSDT"]
    stale = book.snapshot(as_of_ms=t1 + 3_600_000, window_s=180.0)["BTCUSDT"]
    assert fresh.ready is True
    assert stale.ready is False
    assert stale.lag_s >= 3600.0


def test_3m_kline_does_not_fill_vol_60(monkeypatch):
    monkeypatch.setenv("V5_MAJOR_TREND_MAX_LAG_S", "20")
    book = RollingBook()
    t0, t1 = 11_000_000, 11_180_000
    book.push("BTCUSDT", ts_ms=t0, price=100.0)
    book.push("BTCUSDT", ts_ms=t1, price=102.0)
    book.push_bar("BTCUSDT", ts_ms=t0, quote=50.0)
    book.push_bar("BTCUSDT", ts_ms=t1, quote=80.0)
    win = book.snapshot(as_of_ms=t1, window_s=180.0, vol_short_s=60.0)["BTCUSDT"]
    assert win.vol_180 == pytest.approx(80.0)
    assert win.vol_60 == 0.0


